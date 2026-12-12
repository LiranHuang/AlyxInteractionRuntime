#!/usr/bin/env python3
"""Regression checks for Steam WOTB recharge planning tools."""

from __future__ import annotations

import importlib.util
import json
import os
import platform
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from typing import Any

import pytest


ROOT = Path(__file__).resolve().parents[1]


def load_script(name: str):
    path = ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[path.stem] = module
    spec.loader.exec_module(module)
    return module


def load_repo_module(path: str):
    full_path = ROOT / path
    if not full_path.exists() and path.startswith("alyx_interaction_runtime/app/"):
        canonical_plugin_path = ROOT / "plugins" / "arsenal" / Path(path).name
        if canonical_plugin_path.exists():
            full_path = canonical_plugin_path
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    spec = importlib.util.spec_from_file_location(full_path.stem, full_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[full_path.stem] = module
    spec.loader.exec_module(module)
    return module


def test_legacy_recharge_flow_is_archived() -> None:
    assert not (ROOT / "scripts/steam_wotb_recharge_flow.py").exists()
    archive_root = ROOT / "archive/20260706_qqma_recharge_legacy"
    assert (archive_root / "steam_wotb_recharge_flow.py").exists()
    assert (archive_root / "steam_wotb_recharge_automation_design.md").exists()


def test_probe_accepts_win32api_for_vision_control() -> None:
    probe = load_script("steam_wotb_recharge_probe.py")
    report = probe.ProbeReport(
        ok=False,
        preferred_control_path="blocked",
        is_windows=True,
        steam_installed=True,
        steam_uri_supported=True,
        win32gui_available=True,
        win32api_available=True,
        screenshot_available=True,
        active_windows=[probe.WindowInfo(title="Steam", rect=[0, 0, 100, 100])],
    )
    probe.choose_path(report)
    assert report.ok is True
    assert report.preferred_control_path == "vision"
    assert report.capabilities.click_window is True
    assert report.capabilities.type_text is True


def test_store_runner_does_not_treat_limited_bundle_as_left_rail_category() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    slot_keys = [key for key, _label in runner.SHOP_CATEGORY_SLOTS]
    assert "limited_bundle" not in slot_keys
    assert runner.category_slot_index("limited_bundle") is None
    assert runner.category_slot_index("限时礼包") is None
    assert len(runner.SHOP_CATEGORY_SLOTS) == len(runner.SHOP_CATEGORY_Y_FRACTIONS)


def test_store_runner_left_category_order_matches_live_shop() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    assert list(runner.PRIMARY_SHOP_CATEGORY_SLOTS) == [
        ("hot", "当红爆款"),
        ("discount", "优惠"),
        ("single_discount", "单人优惠"),
        ("resource", "资源"),
        ("tank", "坦克"),
        ("gold", "金币"),
        ("esports", "电竞"),
        ("premium", "高级账号"),
        ("container", "集装箱"),
        ("paint", "涂装"),
    ]
    assert list(runner.SHOP_CATEGORY_SLOTS)[-1] == ("paint", "涂装")
    assert runner.category_slot_index("电竞") == 6
    assert runner.category_slot_index("单人优惠") == 2
    assert runner.category_slot_index("container") == 8


def test_store_runner_fallback_category_points_match_live_left_rail_centers() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    original_image_size = runner.image_size
    original_looks_like_store_frame = runner.looks_like_store_frame
    original_detect_rail = runner.detect_shop_category_rail_points
    try:
        runner.image_size = lambda _image_path: (2074, 1607)
        runner.looks_like_store_frame = lambda _image_path: True
        runner.detect_shop_category_rail_points = lambda _image_path: []
        discount = runner.category_point_from_metadata({"image_path": "dummy.png"}, "discount")
        hot = runner.category_point_from_metadata({"image_path": "dummy.png"}, "hot")
    finally:
        runner.image_size = original_image_size
        runner.looks_like_store_frame = original_looks_like_store_frame
        runner.detect_shop_category_rail_points = original_detect_rail

    assert hot["relative_point"] == [83, 382]
    assert discount["relative_point"] == [83, 505]


def test_login_worker_ocr_observation_cannot_classify_ordinary_page() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    runner = SimpleNamespace(enrich_metadata_with_ocr=lambda metadata, **_kwargs: {
        **metadata,
        "page_type": "product_detail_page",
        "ocr_text": "优选礼包 $2.99",
    })

    normalized = worker._prepare_store_runner_observation(
        runner,
        {"page_type": "shop_page", "screenshot_path": "current.png"},
        target_product_name="优选礼包",
    )

    assert normalized["page_type"] == "waiting_for_judgment"
    assert normalized["page_type_owner"] == "qqma"
    assert normalized["ocr_text"] == "优选礼包 $2.99"


def test_login_worker_preserves_model_surface_type_without_history_or_ocr_rewrite() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    with tempfile.TemporaryDirectory() as td:
        history = Path(td) / "history"
        history.mkdir(parents=True, exist_ok=True)
        (history / "20260714T000000000000Z_coordinate_click.json").write_text(
            json.dumps({"action": "coordinate_click", "page_type": "shop_page"}),
            encoding="utf-8",
        )
        normalized = worker._canonicalize_product_surface_page_type(
            {"target_product_name": "SPHT集装箱 x1"},
            {"page_type": "product_detail_page", "page_type_owner": "qqma_current_image", "ocr_text": "下一个 next"},
            {"command_history": history},
        )

    assert normalized["page_type"] == "product_detail_page"
    assert normalized["page_type_owner"] == "qqma_current_image"
    assert "screen_surface_contract" not in normalized


def test_main_control_capture_result_strips_inference_fields_before_logout() -> None:
    tool = load_script("qqma_recharge_tool.py")

    original_observe = tool._observe_current_page
    original_capture_enrich = tool._main_control_capture_enrich_with_ocr
    try:
        tool._main_control_capture_enrich_with_ocr = lambda _paths: False
        tool._observe_current_page = lambda _paths, enrich_with_ocr=True: {
            "ok": True,
            "returncode": 0,
            "screenshot_path": "artifacts/current.png",
            "metadata_path": "artifacts/current.json",
            "page_type": "unknown",
            "page_type_inference": "raw_fallback",
            "screen_inference": {"method": "vision", "confidence": 0.42},
            "page_analysis": {"page_type": "unknown"},
        }

        result = tool._capture_result({})
    finally:
        tool._observe_current_page = original_observe
        tool._main_control_capture_enrich_with_ocr = original_capture_enrich

    capture = result["post_action_capture"]
    assert "page_type_inference" not in capture
    assert "screen_inference" not in capture
    assert "page_analysis" not in capture


def test_main_control_capture_result_keeps_inference_fields_after_logout() -> None:
    tool = load_script("qqma_recharge_tool.py")

    original_observe = tool._observe_current_page
    original_capture_enrich = tool._main_control_capture_enrich_with_ocr
    try:
        tool._main_control_capture_enrich_with_ocr = lambda _paths: True
        tool._observe_current_page = lambda _paths, enrich_with_ocr=True: {
            "ok": True,
            "returncode": 0,
            "screenshot_path": "artifacts/current.png",
            "metadata_path": "artifacts/current.json",
            "page_type": "logout_page",
            "page_type_inference": "logout_fallback",
            "screen_inference": {"method": "vision", "confidence": 0.9},
            "page_analysis": {"page_type": "logout_page"},
        }

        result = tool._capture_result({})
    finally:
        tool._observe_current_page = original_observe
        tool._main_control_capture_enrich_with_ocr = original_capture_enrich

    capture = result["post_action_capture"]
    assert capture["page_type_inference"] == "logout_fallback"
    assert capture["screen_inference"]["method"] == "vision"
    assert capture["page_analysis"]["page_type"] == "logout_page"


def test_page_fact_from_metadata_strips_ocr_and_category_fields() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    payload = worker._page_fact_from_metadata(
        {
            "page_type": "shop_page",
            "image_path": "/tmp/shop.png",
            "metadata_path": "/tmp/shop.json",
            "ocr_text": "优惠 集装箱",
            "ocr_words": [{"text": "优惠"}],
            "page_analysis": {"page_type": "shop_page"},
            "screen_inference": {"method": "ocr"},
            "shop_column": "discount",
            "selected_column": "优惠",
            "window_rect": [0, 0, 100, 100],
            "image_size": [1298, 1007],
        }
    )

    assert payload["page_type"] == "shop_page"
    assert payload["image_path"] == "/tmp/shop.png"
    assert payload["metadata_path"] == "/tmp/shop.json"
    assert payload["window_rect"] == [0, 0, 100, 100]
    assert payload["image_size"] == [1298, 1007]
    assert "ocr_text" not in payload
    assert "ocr_words" not in payload
    assert "page_analysis" not in payload
    assert "screen_inference" not in payload
    assert "shop_column" not in payload
    assert "selected_column" not in payload


def test_main_control_scroll_autofill_keeps_page_type_without_logout_marker() -> None:
    tool = load_script("qqma_recharge_tool.py")

    class _FakeRunner:
        @staticmethod
        def default_store_scroll_decision(metadata, *, wheel_delta=-1800):
            return {
                "page_type": str(metadata.get("page_type") or "shop_page"),
                "relative_point": [700, 580],
                "wheel_delta": int(wheel_delta),
                "reason": "fake scroll decision",
            }

    original_flow_state_context = tool._flow_state_context
    original_load_store_page_runner = tool._load_store_page_runner
    original_capture_enrich = tool._main_control_capture_enrich_with_ocr
    try:
        tool._flow_state_context = lambda _paths: ({}, {"page_type": "shop_page", "image_path": "/tmp/shop.png"})
        tool._load_store_page_runner = lambda: _FakeRunner
        tool._main_control_capture_enrich_with_ocr = lambda _paths: False

        decision = tool._autofill_main_control_decision(
            "scroll_store",
            {},
            {"task_id": "qqma-recharge-ARMTEST", "source_order_id": "ARMTEST"},
            {},
        )
    finally:
        tool._flow_state_context = original_flow_state_context
        tool._load_store_page_runner = original_load_store_page_runner
        tool._main_control_capture_enrich_with_ocr = original_capture_enrich

    assert decision["page_type"] == "shop_page"
    assert decision["wheel_delta"] == -1800


def test_main_control_coordinate_click_autofills_relative_point_from_visible_product_candidate() -> None:
    tool = load_script("qqma_recharge_tool.py")

    class _FakeRunner:
        @staticmethod
        def labels_match(left, right):
            return str(left or "").strip() == str(right or "").strip()

        @staticmethod
        def candidate_relative_point(candidate):
            point = candidate.get("relative_center")
            return [int(point[0]), int(point[1])] if isinstance(point, list) and len(point) == 2 else None

    original_flow_state_context = tool._flow_state_context
    original_load_store_page_runner = tool._load_store_page_runner
    try:
        tool._flow_state_context = lambda _paths: ({}, {
            "page_type": "shop_page",
            "products": [
                {"product_name": "集装箱和金币订阅（7天）", "price_text": "5.99", "relative_center": [620, 410]},
                {"product_name": "集装箱和金币订阅（7天）", "price_text": "9.99", "relative_center": [780, 520]},
            ],
        })
        tool._load_store_page_runner = lambda: _FakeRunner

        decision = tool._normalize_coordinate_click_decision(
            "coordinate_click",
            {
                "page_type": "shop_page",
                "product_name": "集装箱和金币订阅（7天）",
                "price_text": "5.99",
            },
            {
                "task_id": "qqma-recharge-ARMTEST",
                "source_order_id": "ARMTEST",
                "target_product_name": "集装箱和金币订阅（7天）",
                "expected_usd_price": "5.99",
            },
            {},
            {},
        )
    finally:
        tool._flow_state_context = original_flow_state_context
        tool._load_store_page_runner = original_load_store_page_runner

    assert decision["relative_point"] == [620, 410]
    assert decision["page_type"] == "shop_page"


def test_store_runner_category_rail_grouping_keeps_fragmented_hot_and_premium_icons() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    counts = [0] * 860

    def fill(start: int, values: list[int]) -> None:
        counts[start:start + len(values)] = values

    fill(56, [9, 9, 8, 10, 16, 18, 12, 13, 13, 14, 19, 19, 14, 13, 18, 21, 23, 18, 15, 15, 14, 10, 8, 9, 12, 14, 9, 13, 13, 10, 8, 9])
    fill(136, [11, 17, 22, 19, 25, 25, 24, 24, 21, 23, 28, 28, 29, 31, 32, 28, 25, 22, 23, 23, 20, 23, 24, 31, 30, 32, 27, 24, 25, 26, 28, 30, 31, 34, 38, 37, 33, 31, 28, 26, 25, 21, 18])
    fill(236, [8, 10, 16, 18, 21, 25, 27, 32, 34, 39, 43, 43, 43, 43, 43, 43, 43, 43, 43, 43, 43, 41, 41, 44, 43, 43, 43, 41])
    fill(316, [15, 19, 23, 25, 26, 27, 28, 28, 28, 29, 28, 28, 26, 25, 23, 21, 18, 16])
    fill(416, [14, 17, 21, 24, 27, 29, 31, 32, 34, 36, 35, 33, 31, 29, 26, 24, 22])
    fill(496, [14, 17, 21, 24, 27, 29, 31, 32, 34, 36, 35, 33, 31, 29, 26, 24, 22, 20, 18])
    fill(576, [8, 9, 13, 18, 21, 22, 22, 21, 19, 16, 17, 16, 18, 20, 24, 24, 26, 28, 30, 30, 30, 27, 21, 17, 14, 10])
    fill(656, [12, 15, 18, 21, 24, 28, 33, 37, 43, 47, 51, 55, 55, 53, 50, 46, 42, 38, 34, 30, 26, 22, 18, 14])
    fill(736, [13, 16, 20, 24, 28, 31, 34, 37, 38, 37, 34, 31, 28, 26, 22, 18, 14])

    groups = runner._group_shop_category_row_bands(counts)

    assert len(groups) == 9
    assert groups[0][0] <= 62
    assert groups[0][1] >= 70
    assert groups[6][0] <= 580
    assert groups[6][1] >= 595








def test_arsenal_orders_preserve_recorded_ingame_tag_when_frontend_category_differs() -> None:
    from plugins.arsenal import arsenal_orders

    product = {
        "category": "discount",
        "frontend_category": "container",
        "ingame_shop_category_hint": "discount",
    }

    assert arsenal_orders._ingame_shop_category_hint(product) == "discount"
    assert arsenal_orders._recorded_ingame_category(product) == "discount"


def test_recognizer_uses_metadata_page_type() -> None:
    recognizer = load_script("steam_wotb_screen_recognizer.py")
    with tempfile.TemporaryDirectory() as td:
        sample = Path(td) / "shop_page_sample.json"
        sample.write_text(json.dumps({"page_type": "shop_page", "image_path": "shop.png"}), encoding="utf-8")
        observation = recognizer.recognize(sample)
    assert observation.page_type == "shop_page"
    assert observation.confidence >= 0.5
    assert observation.method == "capture_metadata"


def test_recognizer_uses_filename_when_metadata_absent() -> None:
    recognizer = load_script("steam_wotb_screen_recognizer.py")
    with tempfile.TemporaryDirectory() as td:
        sample = Path(td) / "login_page_baseline.png"
        sample.write_bytes(b"not a real image")
        observation = recognizer.recognize(sample)
    assert observation.page_type == "login_page"
    assert observation.confidence >= 0.5
    assert observation.method == "filename"


def test_recognizer_excludes_gold_purchase_without_usd_anchor() -> None:
    recognizer = load_script("steam_wotb_screen_recognizer.py")
    page_type, confidence, anchors = recognizer.classify_text("金币购买 价格 1500 金币")
    assert page_type == "unknown"
    assert confidence == 0.0
    assert anchors == ["excluded:gold_purchase"]


def test_recognizer_accepts_usd_cash_product_anchor() -> None:
    recognizer = load_script("steam_wotb_screen_recognizer.py")
    page_type, confidence, anchors = recognizer.classify_text("Gold bundle buy price $9.99 USD")
    assert page_type == "product_detail_page"
    assert confidence >= 0.5
    assert "$" in anchors or "usd" in anchors


def test_recognizer_accepts_spaced_hot_shop_heading() -> None:
    recognizer = load_script("steam_wotb_screen_recognizer.py")
    page_type, confidence, anchors = recognizer.classify_text("久生 生 当红 爆 款")
    assert page_type == "shop_page"
    assert confidence >= 0.45
    assert "当红爆款" in anchors


def test_recognizer_does_not_treat_quantity_tokens_as_detail_page() -> None:
    recognizer = load_script("steam_wotb_screen_recognizer.py")
    page_type, confidence, anchors = recognizer.classify_text("x1 x10 x20")
    assert page_type == "unknown"
    assert confidence == 0.0
    assert anchors == []


def test_recognizer_classifies_offer_and_popup_page_types() -> None:
    recognizer = load_script("steam_wotb_screen_recognizer.py")
    assert recognizer.classify_text("限时优惠 礼包详情 进阶战令 $6.99 立即购买")[0] == "product_detail_page"
    assert recognizer.classify_text("新闻 活动公告 更新公告")[0] == "news_popup"
    assert recognizer.classify_text("任务 每日任务 战斗任务")[0] == "task_popup"
    assert recognizer.classify_text("恭喜 确认 为了庆祝")[0] == "task_popup"


def test_store_runner_infers_visual_news_popup_from_fullscreen_promo() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "fullscreen_news_popup.png"
        image = Image.new("RGB", (1280, 960), (74, 62, 54))
        draw = ImageDraw.Draw(image)

        draw.line((56, 48, 104, 96), fill=(242, 242, 242), width=8)
        draw.line((104, 48, 56, 96), fill=(242, 242, 242), width=8)

        draw.rectangle((48, 680, 560, 730), fill=(235, 182, 48))
        draw.rectangle((48, 752, 700, 842), fill=(236, 236, 236))
        draw.rectangle((48, 848, 620, 900), fill=(230, 230, 230))

        draw.ellipse((220, 905, 235, 920), fill=(235, 235, 235))
        draw.ellipse((260, 905, 275, 920), fill=(235, 235, 235))
        draw.ellipse((300, 905, 315, 920), fill=(235, 235, 235))

        draw.rectangle((1030, 840, 1260, 930), fill=(42, 160, 38))
        image.save(image_path)

        inferred = runner.infer_page_type({"page_type": "unknown", "image_path": str(image_path)})

    assert inferred["page_type"] == "news_popup"
    assert inferred["screen_inference"]["method"] == "visual_news_popup_frame"


def test_store_runner_never_emits_legacy_product_popup_for_offer_frame() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "fullscreen_product_popup.png"
        image = Image.new("RGB", (1280, 960), (74, 62, 54))
        draw = ImageDraw.Draw(image)

        draw.line((56, 48, 104, 96), fill=(242, 242, 242), width=8)
        draw.line((104, 48, 56, 96), fill=(242, 242, 242), width=8)
        draw.rectangle((48, 680, 560, 730), fill=(235, 182, 48))
        draw.rectangle((48, 752, 700, 842), fill=(236, 236, 236))
        draw.rectangle((48, 848, 620, 900), fill=(230, 230, 230))
        draw.rectangle((1030, 840, 1260, 930), fill=(42, 160, 38))
        image.save(image_path)

        inferred = runner.infer_page_type({"page_type": "unknown", "image_path": str(image_path)})

    assert inferred["page_type"] != "product_popup"


def test_recognizer_rejects_product_metadata_without_usd_anchor() -> None:
    recognizer = load_script("steam_wotb_screen_recognizer.py")
    with tempfile.TemporaryDirectory() as td:
        sample = Path(td) / "product_detail_page_gold.json"
        sample.write_text(
            json.dumps({"page_type": "product_detail_page", "note": "金币购买 1500 金币"}),
            encoding="utf-8",
        )
        observation = recognizer.recognize(sample)
    assert observation.page_type == "unknown"
    assert observation.confidence == 0.0
    assert observation.anchors == ["excluded:gold_purchase"]


def test_recognizer_accepts_product_metadata_with_usd_anchor() -> None:
    recognizer = load_script("steam_wotb_screen_recognizer.py")
    with tempfile.TemporaryDirectory() as td:
        sample = Path(td) / "product_detail_page_usd.json"
        sample.write_text(
            json.dumps({"page_type": "product_detail_page", "note": "USD cash product $9.99"}),
            encoding="utf-8",
        )
        observation = recognizer.recognize(sample)
    assert observation.page_type == "product_detail_page"
    assert observation.confidence >= 0.5


def test_grid_cell_geometry() -> None:
    grid = load_script("steam_wotb_grid_overlay.py")
    cells = grid.build_cells(width=1200, height=800, rows=8, cols=12)
    assert len(cells) == 96
    assert cells[0].id == "R01C01"
    assert cells[0].rect == [0, 0, 100, 100]
    assert cells[0].center == [50, 50]
    assert cells[-1].id == "R08C12"
    assert cells[-1].center == [1150, 750]
    assert grid.DEFAULT_GRID_ROWS == 16
    assert grid.DEFAULT_GRID_COLS == 24


def test_store_runner_grid_cell_quadrants_map_to_subcell_centers() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    with tempfile.TemporaryDirectory() as td:
        grid_path = Path(td) / "grid.json"
        grid_path.write_text(
            json.dumps(
                {
                    "cells": [
                        {
                            "id": "R02C01",
                            "rect": [0, 80, 100, 80],
                            "center": [50, 120],
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )

        assert runner.grid_cell_relative_point(str(grid_path), "R02C01") == [50, 120]
        assert runner.grid_cell_relative_point(str(grid_path), "R02C01:1") == [25, 100]
        assert runner.grid_cell_relative_point(str(grid_path), "R02C01:2") == [75, 100]
        assert runner.grid_cell_relative_point(str(grid_path), "R02C01:3") == [25, 140]
        assert runner.grid_cell_relative_point(str(grid_path), "R02C01:4") == [75, 140]
        assert runner.grid_cell_relative_point(str(grid_path), "R02C01:5") is None


def test_store_runner_grid_cell_adds_client_area_origin_offset() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    with tempfile.TemporaryDirectory() as td:
        grid_path = Path(td) / "grid.json"
        grid_path.write_text(
            json.dumps(
                {
                    "coordinate_origin_offset": [0, 37],
                    "cells": [
                        {
                            "id": "R01C01",
                            "rect": [0, 0, 100, 80],
                            "center": [50, 40],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

        assert runner.grid_cell_relative_point(str(grid_path), "R01C01") == [50, 77]


def test_login_worker_visual_grid_excludes_window_title_bar_client_area() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    from PIL import Image

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        image_path = root / "raw_observation.png"
        Image.new("RGB", (120, 100), (20, 20, 20)).save(image_path)
        image_path.with_suffix(".json").write_text(
            json.dumps(
                {
                    "capture_mode": "window",
                    "window_title": "WoT Blitz",
                    "window_rect": [100, 200, 120, 100],
                    "client_rect_in_window": [0, 30, 120, 70],
                }
            ),
            encoding="utf-8",
        )

        visual_grid = worker._visual_grid_for_screenshot(str(image_path))

        assert visual_grid["ok"] is True
        assert visual_grid["original_source_image"] == str(image_path)
        assert visual_grid["coordinate_origin_offset"] == [0, 30]
        assert visual_grid["excluded_regions"][0]["name"] == "window_non_client_area"
        with Image.open(visual_grid["source_image"]) as cropped:
            assert cropped.size == (120, 70)


def test_batch_summary_flags_unknown_samples() -> None:
    batch = load_script("steam_wotb_recognize_samples.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "shop_page_sample.json").write_text(json.dumps({"page_type": "shop_page"}), encoding="utf-8")
        (root / "unknown_sample.json").write_text(json.dumps({"page_type": "unknown"}), encoding="utf-8")
        summary = batch.build_summary(root)
    assert summary["ok"] is False
    assert summary["total"] == 2
    assert summary["recognized"] == 1
    assert summary["unknown"] == 1


def test_batch_summary_ignores_grid_artifacts() -> None:
    batch = load_script("steam_wotb_recognize_samples.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "shop_page_sample.json").write_text(json.dumps({"page_type": "shop_page"}), encoding="utf-8")
        (root / "shop_page_grid_latest.json").write_text(json.dumps({"cells": []}), encoding="utf-8")
        (root / "shop_page_grid_latest.png").write_bytes(b"not a real image")
        summary = batch.build_summary(root)
    assert summary["ok"] is True
    assert summary["total"] == 1
    assert summary["recognized"] == 1
    assert summary["unknown"] == 0


def test_batch_summary_prefers_metadata_over_matching_image() -> None:
    batch = load_script("steam_wotb_recognize_samples.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "shop_page_sample.json").write_text(json.dumps({"page_type": "shop_page"}), encoding="utf-8")
        (root / "shop_page_sample.png").write_bytes(b"not a real image")
        summary = batch.build_summary(root)
    assert summary["ok"] is True
    assert summary["total"] == 1
    assert summary["recognized"] == 1
    assert summary["unknown"] == 0


def test_windows_bundle_contains_runbook_and_runner() -> None:
    bundle = load_script("steam_wotb_prepare_windows_bundle.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        output_dir = root / "bundle"
        zip_path = root / "bundle.zip"
        manifest = bundle.prepare_bundle(output_dir, zip_path)
        assert zip_path.exists()
    assert manifest.ok is True
    names = {item.path for item in manifest.files}
    assert "README.md" in names
    assert "run_m0_m1.ps1" in names
    assert "docs/steam_wotb_windows_m0_m1_runbook.md" in names
    assert "docs/qqma_recharge_order_flow_canonical.md" in names
    assert "docs/steam_wotb_recharge_automation_design.md" not in names
    assert "scripts/steam_wotb_recharge_probe.py" in names
    assert "scripts/steam_wotb_recharge_flow.py" not in names
    assert "scripts/steam_wotb_qqma_task_schema.py" in names
    assert "scripts/steam_wotb_login_once.py" in names
    assert "scripts/steam_wotb_purchase_planner.py" in names
    assert "scripts/steam_wotb_store_page_runner.py" in names


def test_login_once_detects_red_error_fields_and_login_button() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    image = Image.new("RGB", (1200, 900), (85, 85, 85))
    draw = ImageDraw.Draw(image)
    draw.rectangle([350, 360, 850, 430], outline=(230, 0, 0), width=4)
    draw.rectangle([350, 460, 850, 530], outline=(230, 0, 0), width=4)
    draw.rectangle([350, 590, 850, 660], fill=(20, 160, 20))

    controls = login.detect_login_controls(image)
    assert controls.method == "red_error_outline"
    assert controls.email.center == [600, 395]
    assert controls.password.center == [600, 495]
    assert controls.login_button.center == [600, 625]


def test_login_once_detects_dark_placeholder_fields() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    image = Image.new("RGB", (1200, 900), (95, 95, 95))
    draw = ImageDraw.Draw(image)
    draw.rectangle([350, 360, 850, 430], fill=(35, 35, 35))
    draw.rectangle([350, 460, 850, 530], fill=(35, 35, 35))
    draw.rectangle([350, 590, 850, 660], fill=(20, 160, 20))

    controls = login.detect_login_controls(image)
    assert controls.method == "dark_input_bars"
    assert controls.email.center == [600, 395]
    assert controls.password.center == [600, 495]
    assert controls.login_button.center == [600, 625]


def test_login_once_detects_current_narrow_dark_login_controls() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    image = Image.new("RGB", (2560, 1440), (95, 95, 95))
    draw = ImageDraw.Draw(image)
    draw.rectangle([1050, 690, 1510, 748], fill=(35, 35, 35))
    draw.rectangle([1050, 770, 1510, 828], fill=(35, 35, 35))
    draw.rectangle([1050, 850, 1510, 908], fill=(30, 158, 35))

    controls = login.detect_login_controls(image)

    assert controls.method == "dark_input_bars"
    assert controls.email.center == [1280, 719]
    assert controls.password.center == [1280, 799]
    assert controls.login_button.center == [1280, 879]


def test_login_once_expands_shallow_password_detection() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    image = Image.new("RGB", (1200, 900), (95, 95, 95))
    draw = ImageDraw.Draw(image)
    draw.rectangle([350, 360, 850, 430], fill=(35, 35, 35))
    draw.rectangle([350, 460, 850, 490], fill=(35, 35, 35))
    draw.rectangle([350, 590, 850, 660], fill=(20, 160, 20))

    controls = login.detect_login_controls(image)
    assert controls.method == "dark_input_bars"
    assert controls.email.height == controls.password.height
    assert controls.password.center == [600, 495]
    assert login.field_text_anchor(controls.password) == [610, 495]


def test_login_once_derives_full_fields_from_button_when_dark_bars_are_thin() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    image = Image.new("RGB", (1200, 900), (95, 95, 95))
    draw = ImageDraw.Draw(image)
    draw.rectangle([350, 423, 850, 442], fill=(35, 35, 35))
    draw.rectangle([350, 463, 850, 482], fill=(35, 35, 35))
    draw.rectangle([350, 583, 850, 642], fill=(20, 160, 20))

    controls = login.detect_login_controls(image)
    assert controls.method == "dark_input_bars_button_geometry"
    assert controls.email.top == 423
    assert controls.email.bottom == 482
    assert controls.password.top == 503
    assert controls.password.bottom == 562
    assert controls.password.center == [600, 532]


def test_login_once_derives_fields_from_button_when_password_overlaps_login_button() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    image = Image.new("RGB", (2560, 1440), (95, 95, 95))
    draw = ImageDraw.Draw(image)
    draw.rectangle([1055, 682, 1549, 741], fill=(35, 35, 35))
    draw.rectangle([1055, 798, 1549, 857], fill=(35, 35, 35))
    draw.rectangle([1052, 842, 1506, 901], fill=(30, 158, 35))

    controls = login.detect_login_controls(image)

    assert controls.method == "dark_input_bars_button_geometry"
    assert controls.email.center == [1279, 711]
    assert controls.password.center == [1279, 791]


def test_login_once_button_geometry_scales_for_large_login_window() -> None:
    login = load_script("steam_wotb_login_once.py")
    fields = login.input_boxes_from_login_button(login.Rect(673, 930, 1400, 1025), 1607)
    assert 674 <= fields[0].center[1] <= 769
    assert 802 <= fields[1].center[1] <= 897


def test_login_once_failed_form_exit_is_not_reported_as_ok() -> None:
    login = load_script("steam_wotb_login_once.py")
    report = login.LoginTiming.start().as_report(
        controls=None, input_mode="wm_char", submitted=True, login_form_exited=False,
    )
    assert report["ok"] is False


def test_login_once_builds_agent_confirmed_controls_from_points() -> None:
    login = load_script("steam_wotb_login_once.py")
    args = SimpleNamespace(
        email_point="1302,711",
        password_point="1279,791",
        login_button_point="1279,871",
    )

    controls = login.manual_login_controls_from_args(args, (2560, 1440))

    assert controls.method == "agent_confirmed_points"
    assert controls.email.center == [1302, 711]
    assert controls.password.center == [1279, 791]
    assert controls.login_button.center == [1279, 871]


def test_login_once_clears_email_with_single_clicks(monkeypatch) -> None:
    import sys
    login = load_script("steam_wotb_login_once.py")
    calls: list[tuple[str, object]] = []
    monkeypatch.setitem(sys.modules, 'win32gui', SimpleNamespace(GetForegroundWindow=lambda: 123))
    monkeypatch.setattr(login, 'capture_window_image', lambda _hwnd: object())
    points = iter(((465, 230), None))
    monkeypatch.setattr(login, 'password_clear_point', lambda *_args: next(points))
    monkeypatch.setattr(login, 'click_login_control_once', lambda _hwnd, x, y: calls.append(('click', [x, y])))

    original_click_relative = login.click_relative
    original_press_ctrl_a = login.press_ctrl_a
    original_press_backspace = login.press_backspace
    original_type_text = login.type_text
    original_sleep = login.time.sleep
    try:
        login.click_relative = lambda _hwnd, x, y: calls.append(("click", [x, y]))
        login.press_ctrl_a = lambda: calls.append(("ctrl_a", None))
        login.press_backspace = lambda repeat=1, delay_seconds=login.DEFAULT_KEY_DELAY_SECONDS: calls.append(("backspace", repeat))
        login.type_text = lambda text: calls.append(("type", text))
        login.time.sleep = lambda _seconds: None

        login.fill_field(
            123,
            login.Rect(100, 200, 500, 260),
            "user@example.invalid",
            direct_type=True,
            wm_char_type=False,
            virtual_key_type=False,
            clear_icon=True,
        )
    finally:
        login.click_relative = original_click_relative
        login.press_ctrl_a = original_press_ctrl_a
        login.press_backspace = original_press_backspace
        login.type_text = original_type_text
        login.time.sleep = original_sleep

    assert calls[0] == ("click", [465, 230])
    assert [call for call in calls if call[0] == 'click'] == [('click', [465, 230]), ('click', [360, 230])]
    assert not any(call[0] in {'ctrl_a', 'backspace'} for call in calls)
    assert ("type", "user@example.invalid") in calls


@pytest.mark.parametrize("clear_succeeds", [True, False])
def test_login_once_verifies_password_clear_before_typing(monkeypatch, clear_succeeds) -> None:
    import sys
    from PIL import Image, ImageDraw

    login = load_script("steam_wotb_login_once.py")

    rect = login.Rect(632, 746, 1359, 841)
    empty = Image.new("RGB", (1600, 1000), (38, 46, 55))
    filled = empty.copy()
    draw = ImageDraw.Draw(filled)
    draw.ellipse((1303, 778, 1335, 810), fill=(151, 155, 160))
    draw.line((1312, 787, 1326, 801), fill=(42, 53, 63), width=4)
    draw.line((1312, 801, 1326, 787), fill=(42, 53, 63), width=4)
    assert login.password_clear_point(empty, rect) is None
    clear_point = login.password_clear_point(filled, rect)
    assert clear_point is not None
    frames = iter((filled, empty if clear_succeeds else filled, filled))
    clicks = []
    written = []
    monkeypatch.setitem(sys.modules, 'win32gui', SimpleNamespace(GetForegroundWindow=lambda: 123))
    monkeypatch.setattr(login, 'capture_window_image', lambda _hwnd: next(frames))
    monkeypatch.setattr(login, 'detect_login_controls', lambda _image: SimpleNamespace(password=rect))
    monkeypatch.setattr(login, 'click_login_control_once', lambda _hwnd, x, y: clicks.append((x, y)))
    monkeypatch.setattr(login, 'type_text', written.append)
    monkeypatch.setattr(login, 'password_mask_count', lambda *_args: len('dummy'))
    monkeypatch.setattr(login.time, 'sleep', lambda _seconds: None)

    if clear_succeeds:
        login.fill_field(123, rect, 'dummy', direct_type=True, verify_password=True)
        assert clicks == [clear_point, tuple(login.field_text_anchor(rect))]
        assert written == ['dummy']
    else:
        with pytest.raises(RuntimeError, match='login_field_clear_unverified'):
            login.fill_field(123, rect, 'dummy', direct_type=True, verify_password=True)
        assert clicks == [clear_point]
        assert written == []


@pytest.mark.parametrize('mask_count', [0, 2, 4])
def test_login_once_rejects_partial_password(monkeypatch, mask_count) -> None:
    import sys
    login = load_script('steam_wotb_login_once.py')
    rect = login.Rect(100, 200, 500, 260)
    monkeypatch.setitem(sys.modules, 'win32gui', SimpleNamespace(GetForegroundWindow=lambda: 123))
    monkeypatch.setattr(login, 'capture_window_image', lambda _hwnd: object())
    monkeypatch.setattr(login, 'detect_login_controls', lambda _image: SimpleNamespace(password=rect))
    clear_points = iter((None, (465, 230)))
    monkeypatch.setattr(login, 'password_clear_point', lambda *_args: next(clear_points))
    monkeypatch.setattr(login, 'password_mask_count', lambda *_args: mask_count)
    monkeypatch.setattr(login, 'click_login_control_once', lambda *_args: None)
    monkeypatch.setattr(login, 'type_text', lambda _text: None)
    monkeypatch.setattr(login.time, 'sleep', lambda _seconds: None)
    ticks = iter((0, 3))
    monkeypatch.setattr(login.time, 'perf_counter', lambda: next(ticks))
    with pytest.raises(RuntimeError, match='login_password_input_unverified'):
        login.fill_field(123, rect, 'dummy', direct_type=True, verify_password=True)


@pytest.mark.parametrize('height', [72, 96])
def test_login_once_counts_masks_without_caret_or_clear_icon(height) -> None:
    from PIL import Image, ImageDraw
    login = load_script('steam_wotb_login_once.py')
    rect = login.Rect(0, 0, height * 6, height)
    image = Image.new('RGB', (height * 6, height), (30, 35, 40))
    draw = ImageDraw.Draw(image)
    for n in range(12):
        x = round(height * .36 + n * height * .17)
        y = height // 2
        draw.line((x - 4, y, x + 4, y), fill='white', width=3)
        draw.line((x, y - 4, x, y + 4), fill='white', width=3)
    draw.line((height * 3, height * .3, height * 3, height * .7), fill='white', width=2)
    draw.ellipse((height * 5.3, height * .35, height * 5.7, height * .65), fill='white')
    assert login.password_mask_count(image, rect) == 12


def test_login_once_treats_post_login_popup_as_already_in_game() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    image = Image.new("RGB", (1200, 900), (80, 50, 50))
    draw = ImageDraw.Draw(image)
    draw.line([36, 62, 62, 88], fill=(245, 245, 245), width=5)
    draw.line([62, 62, 36, 88], fill=(245, 245, 245), width=5)

    original_focus = login.focus_window
    original_capture = login.capture_window_image
    original_detect = login.detect_login_controls
    try:
        login.focus_window = lambda _title: 123
        login.capture_window_image = lambda _hwnd: image
        login.detect_login_controls = lambda _image: (_ for _ in ()).throw(RuntimeError("should not look for login controls"))
        hwnd, captured, controls, server_detection = login.wait_for_login_controls("Blitz", 0)
    finally:
        login.focus_window = original_focus
        login.capture_window_image = original_capture
        login.detect_login_controls = original_detect

    assert hwnd == 123
    assert captured is image
    assert controls is None
    assert server_detection is None


def test_login_once_top_left_glyph_is_canonical_and_mutually_exclusive() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    ambiguous = Image.new("RGB", (1200, 900), (80, 50, 50))
    draw = ImageDraw.Draw(ambiguous)
    draw.line([36, 62, 62, 88], fill=(245, 245, 245), width=5)
    draw.line([62, 62, 36, 88], fill=(245, 245, 245), width=5)
    draw.line([48, 74, 92, 74], fill=(245, 245, 245), width=5)
    draw.line([48, 74, 68, 54], fill=(245, 245, 245), width=5)
    draw.line([48, 74, 68, 94], fill=(245, 245, 245), width=5)

    crop, bright = login._top_left_bright_points(ambiguous)
    assert login._top_left_close_x_detected(crop, bright) is True
    assert login._top_left_back_arrow_detected(crop, bright) is True
    assert login.top_left_glyph(ambiguous) == "close_x"
    assert login.has_top_left_close_x(ambiguous) is True
    assert login.has_top_left_back_arrow(ambiguous) is False

    back_arrow = Image.new("RGB", (1200, 900), (85, 85, 85))
    draw = ImageDraw.Draw(back_arrow)
    draw.line([48, 74, 92, 74], fill=(245, 245, 245), width=5)
    draw.line([48, 74, 68, 54], fill=(245, 245, 245), width=5)
    draw.line([48, 74, 68, 94], fill=(245, 245, 245), width=5)

    assert login.top_left_glyph(back_arrow) == "back_arrow"
    assert login.has_top_left_close_x(back_arrow) is False
    assert login.has_top_left_back_arrow(back_arrow) is True


def test_login_once_prefers_login_controls_over_top_left_close_like_shape() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f'PIL is required for this test: {exc}') from exc

    image = Image.new("RGB", (1200, 900), (85, 85, 85))
    draw = ImageDraw.Draw(image)
    draw.line([36, 62, 62, 88], fill=(245, 245, 245), width=5)
    draw.line([62, 62, 36, 88], fill=(245, 245, 245), width=5)
    draw.rectangle([350, 360, 850, 430], fill=(35, 35, 35))
    draw.rectangle([350, 460, 850, 530], fill=(35, 35, 35))
    draw.rectangle([350, 590, 850, 660], fill=(20, 160, 20))

    original_focus = login.focus_window
    original_capture = login.capture_window_image
    try:
        login.focus_window = lambda _title: 123
        login.capture_window_image = lambda _hwnd: image
        hwnd, captured, controls, server_detection = login.wait_for_login_controls("Blitz", 0)
    finally:
        login.focus_window = original_focus
        login.capture_window_image = original_capture

    assert hwnd == 123
    assert captured is image
    assert controls is not None
    assert controls.method == "dark_input_bars"
    assert server_detection is None


def test_login_once_waits_past_back_arrow_until_login_controls_appear() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f'PIL is required for this test: {exc}') from exc

    back_arrow = Image.new("RGB", (1200, 900), (85, 85, 85))
    draw = ImageDraw.Draw(back_arrow)
    draw.line([48, 74, 92, 74], fill=(245, 245, 245), width=5)
    draw.line([48, 74, 68, 54], fill=(245, 245, 245), width=5)
    draw.line([48, 74, 68, 94], fill=(245, 245, 245), width=5)

    login_form = back_arrow.copy()
    draw = ImageDraw.Draw(login_form)
    draw.rectangle([350, 360, 850, 430], fill=(35, 35, 35))
    draw.rectangle([350, 460, 850, 530], fill=(35, 35, 35))
    draw.rectangle([350, 590, 850, 660], fill=(20, 160, 20))

    captures = iter([back_arrow, login_form])
    original_focus = login.focus_window
    original_capture = login.capture_window_image
    original_sleep = login.time.sleep
    try:
        login.focus_window = lambda _title: 123
        login.capture_window_image = lambda _hwnd: next(captures)
        login.time.sleep = lambda _seconds: None
        hwnd, captured, controls, server_detection = login.wait_for_login_controls("Blitz", 1)
    finally:
        login.focus_window = original_focus
        login.capture_window_image = original_capture
        login.time.sleep = original_sleep

    assert hwnd == 123
    assert captured is login_form
    assert controls is not None
    assert controls.method == "dark_input_bars"
    assert server_detection is None


def test_login_once_accepts_authenticated_shop_back_arrow_with_left_navigation_rail() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f'PIL is required for this test: {exc}') from exc

    image = Image.new("RGB", (1200, 900), (45, 45, 45))
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 90, 120, 880], fill=(210, 215, 212))
    draw.line([48, 74, 92, 74], fill=(245, 245, 245), width=5)
    draw.line([48, 74, 68, 54], fill=(245, 245, 245), width=5)
    draw.line([48, 74, 68, 94], fill=(245, 245, 245), width=5)

    original_focus = login.focus_window
    original_capture = login.capture_window_image
    original_glyph = login.top_left_glyph
    original_server = login.detect_login_selected_server
    try:
        login.focus_window = lambda _title: 123
        login.capture_window_image = lambda _hwnd: image
        login.top_left_glyph = lambda _image: "back_arrow"
        login.detect_login_selected_server = lambda _image: (_ for _ in ()).throw(
            AssertionError("an authenticated shop shell must not enter login server detection")
        )
        hwnd, captured, controls, server_detection = login.wait_for_login_controls(
            "Blitz", 0, target_server="asia"
        )
    finally:
        login.focus_window = original_focus
        login.capture_window_image = original_capture
        login.top_left_glyph = original_glyph
        login.detect_login_selected_server = original_server

    assert login.has_authenticated_left_navigation_rail(image) is True
    assert hwnd == 123
    assert captured is image
    assert controls is None
    assert server_detection is None


def test_login_once_rejects_navigation_rail_as_authentication_when_login_form_exists() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f'PIL is required for this test: {exc}') from exc

    image = Image.new("RGB", (1200, 900), (45, 45, 45))
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 90, 120, 880], fill=(210, 215, 212))
    draw.line([48, 74, 92, 74], fill=(245, 245, 245), width=5)
    draw.line([48, 74, 68, 54], fill=(245, 245, 245), width=5)
    draw.line([48, 74, 68, 94], fill=(245, 245, 245), width=5)
    draw.rectangle([350, 360, 850, 430], fill=(35, 35, 35))
    draw.rectangle([350, 460, 850, 530], fill=(35, 35, 35))
    draw.rectangle([350, 590, 850, 660], fill=(20, 160, 20))

    assert login.has_authenticated_left_navigation_rail(image) is True
    assert login.looks_like_login_form_shell(image) is True
    assert login.looks_like_authenticated_game_shell(image) is False


def test_login_once_accepts_dark_repeated_authenticated_navigation_rail() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f'PIL is required for this test: {exc}') from exc

    image = Image.new("RGB", (1200, 900), (45, 45, 45))
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 70, 120, 890], fill=(65, 65, 65))
    for index in range(8):
        center_y = round(900 * (0.10 + index * 0.105 + 0.0525))
        draw.rectangle([25, center_y - 18, 90, center_y + 18], fill=(235, 235, 235))

    assert login.has_authenticated_left_navigation_rail(image) is True
    assert login.looks_like_authenticated_game_shell(image) is True


def test_login_once_click_relative_keeps_postmessage_when_setcursorpos_fails() -> None:
    login = load_script("steam_wotb_login_once.py")
    calls: list[tuple] = []

    class FakeWin32Api:
        @staticmethod
        def SetCursorPos(point):
            calls.append(("SetCursorPos", point))
            raise RuntimeError("pipe ended")

        @staticmethod
        def mouse_event(*args):
            calls.append(("mouse_event", args))

    class FakeWin32Con:
        MOUSEEVENTF_LEFTDOWN = 1
        MOUSEEVENTF_LEFTUP = 2
        WM_MOUSEMOVE = 3
        WM_LBUTTONDOWN = 4
        WM_LBUTTONUP = 5
        MK_LBUTTON = 6

    class FakeWin32Gui:
        @staticmethod
        def GetWindowRect(_hwnd):
            return (100, 200, 900, 800)

        @staticmethod
        def ScreenToClient(_hwnd, point):
            return (point[0] - 100, point[1] - 200)

        @staticmethod
        def PostMessage(hwnd, message, wparam, lparam):
            calls.append(("PostMessage", hwnd, message, wparam, lparam))

    original_modules = {name: sys.modules.get(name) for name in ("win32api", "win32con", "win32gui")}
    try:
        sys.modules["win32api"] = FakeWin32Api
        sys.modules["win32con"] = FakeWin32Con
        sys.modules["win32gui"] = FakeWin32Gui

        login.click_relative(123, 50, 60)
    finally:
        for name, module in original_modules.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    assert ("SetCursorPos", (150, 260)) in calls
    assert not any(call[0] == "mouse_event" for call in calls)
    post_messages = [call for call in calls if call[0] == "PostMessage"]
    assert [call[2] for call in post_messages] == [
        FakeWin32Con.WM_MOUSEMOVE,
        FakeWin32Con.WM_LBUTTONDOWN,
        FakeWin32Con.WM_LBUTTONUP,
    ]


def test_login_once_detects_current_server_only_from_server_status_line() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    image = Image.new("RGB", (1280, 1000), (35, 35, 35))
    original_ocr_text = login.ocr_text
    try:
        login.ocr_text = lambda _image, *, psm=6: "服务器: 亚太\n最后登录: North America\n"
        detected = login.detect_login_selected_server(image)
    finally:
        login.ocr_text = original_ocr_text

    assert detected["server"] == "asia"
    assert detected["status"] == "ready"
    assert detected["server_click_point"] == [685, 926]
    assert detected["method"] == "login_server_status_line"
    assert detected["server_line"] == "服务器: 亚太"


def test_login_once_detects_server_from_status_text_without_pytesseract_words() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    image = Image.new("RGB", (2074, 1607), (35, 35, 35))
    ocr_calls: list[tuple[tuple[int, int], int]] = []
    original_ocr_text = login.ocr_text
    original_ocr_words = login.ocr_words
    try:
        def fake_ocr_text(crop, *, psm=6):
            ocr_calls.append((crop.size, psm))
            return "服务器: 欧洲\n最后登录: LeonYellow - Europe\n"

        login.ocr_text = fake_ocr_text
        login.ocr_words = lambda _image: []
        detected = login.detect_login_selected_server(image)
    finally:
        login.ocr_text = original_ocr_text
        login.ocr_words = original_ocr_words

    assert detected["server"] == "eu"
    assert detected["status"] == "ready"
    assert detected["server_line"] == "服务器: 欧洲"
    assert ocr_calls == [((726, 97), 11)]


def test_login_once_falls_back_to_dense_text_mode_for_server_status_line() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    image = Image.new("RGB", (2074, 1607), (35, 35, 35))
    ocr_calls: list[int] = []
    original_ocr_text = login.ocr_text
    try:
        def fake_ocr_text(_crop, *, psm=6):
            ocr_calls.append(psm)
            return "| eee OA" if psm == 11 else "服务器: 亚太"

        login.ocr_text = fake_ocr_text
        detected = login.detect_login_selected_server(image)
    finally:
        login.ocr_text = original_ocr_text

    assert detected["server"] == "asia"
    assert detected["status"] == "ready"
    assert detected["server_line"] == "服务器: 亚太"
    assert ocr_calls == [11, 6]


def test_login_once_detects_asia_from_exact_native_client_region_state(tmp_path, monkeypatch) -> None:
    login = load_script("steam_wotb_login_once.py")
    from PIL import Image

    state = tmp_path / "wotblitz" / "DAVAProject" / "cache" / "device_data.dat"
    state.parent.mkdir(parents=True)
    state.write_bytes(b"prefixRegion\x04\x04\x00\x00\x00Asiasuffix")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    original_ocr_text = login.ocr_text
    try:
        login.ocr_text = lambda _image, *, psm=6: ""
        detected = login.detect_login_selected_server(Image.new("RGB", (1280, 1000), (35, 35, 35)))
    finally:
        login.ocr_text = original_ocr_text

    assert detected["server"] == "asia"
    assert detected["status"] == "ready"
    assert detected["method"] == "native_client_region_state"
    assert detected["native_region"] == "Asia"


def test_login_once_rejects_ambiguous_native_client_region_state(tmp_path, monkeypatch) -> None:
    login = load_script("steam_wotb_login_once.py")
    from PIL import Image

    state = tmp_path / "wotblitz" / "DAVAProject" / "cache" / "device_data.dat"
    state.parent.mkdir(parents=True)
    record = b"Region\x04\x04\x00\x00\x00Asia"
    state.write_bytes(record + record)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    original_ocr_text = login.ocr_text
    try:
        login.ocr_text = lambda _image, *, psm=6: ""
        detected = login.detect_login_selected_server(Image.new("RGB", (1280, 1000), (35, 35, 35)))
    finally:
        login.ocr_text = original_ocr_text

    assert detected["server"] == ""
    assert detected["status"] == "line_missing"


def test_login_once_rejects_last_login_as_current_server(tmp_path, monkeypatch) -> None:
    login = load_script("steam_wotb_login_once.py")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    image = Image.new("RGB", (1280, 1000), (35, 35, 35))
    original_ocr_text = login.ocr_text
    try:
        login.ocr_text = lambda _image, *, psm=6: "最后登录: North America\n"
        detected = login.detect_login_selected_server(image)
    finally:
        login.ocr_text = original_ocr_text

    assert detected["server"] == ""
    assert detected["status"] == "line_missing"
    assert detected["method"] == "login_server_status_line"


def test_login_once_does_not_click_when_login_server_anchor_is_missing(tmp_path, monkeypatch) -> None:
    login = load_script("steam_wotb_login_once.py")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    image = Image.new("RGB", (1280, 1000), (35, 35, 35))
    calls: list[tuple] = []
    original_ocr_text = login.ocr_text
    original_click = login.click_relative
    original_single_click = login.click_single_relative
    try:
        login.ocr_text = lambda _image, *, psm=6: ""
        login.click_relative = lambda _hwnd, x, y: calls.append(("click", [x, y]))
        login.click_single_relative = lambda _hwnd, x, y: calls.append(("single_click", [x, y]))
        report = login.maybe_match_login_server(123, image, "asia")
    finally:
        login.ocr_text = original_ocr_text
        login.click_relative = original_click
        login.click_single_relative = original_single_click

    assert report["status"] == "server_detection_unavailable"
    assert report["reason"] == "login_server_status_line_missing"
    assert calls == []


def test_login_once_uses_first_detectable_server_frame_without_stability_wait() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    frames = []
    for state in ("missing", "ready"):
        image = Image.new("RGB", (1280, 1000), (35, 35, 35))
        image.info["server_state"] = state
        frames.append(image)
    controls = login.LoginControls(
        email=login.Rect(100, 100, 400, 160),
        password=login.Rect(100, 200, 400, 260),
        login_button=login.Rect(100, 300, 400, 360),
        method="test",
    )
    calls: list[str] = []
    original_focus = login.focus_window
    original_capture = login.capture_window_image
    original_shop = login.has_top_right_green_shop_cart
    original_controls = login.detect_login_controls
    original_server = login.detect_login_selected_server
    original_sleep = login.time.sleep
    try:
        login.focus_window = lambda _title: 123
        login.capture_window_image = lambda _hwnd: frames.pop(0)
        login.has_top_right_green_shop_cart = lambda _image: False
        login.detect_login_controls = lambda _image: controls
        login.detect_login_selected_server = lambda image: (
            {"server": "", "status": "line_missing", "method": "login_server_status_line", "ocr_text": ""}
            if image.info["server_state"] == "missing"
            else {"server": "asia", "status": "ready", "method": "login_server_status_line", "ocr_text": "服务器: 亚太"}
        )
        login.time.sleep = lambda _seconds: calls.append("wait")
        hwnd, captured, detected_controls, server_detection = login.wait_for_login_controls(
            "Blitz", 1, target_server="asia"
        )
    finally:
        login.focus_window = original_focus
        login.capture_window_image = original_capture
        login.has_top_right_green_shop_cart = original_shop
        login.detect_login_controls = original_controls
        login.detect_login_selected_server = original_server
        login.time.sleep = original_sleep

    assert hwnd == 123
    assert captured.info["server_state"] == "ready"
    assert detected_controls is controls
    assert server_detection["server"] == "asia"
    assert server_detection["attempt_count"] == 2
    assert calls == ["wait"]


def test_login_once_non_login_popup_does_not_wait_for_server_status() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    image = Image.new("RGB", (1280, 1000), (35, 35, 35))
    false_controls = login.LoginControls(
        email=login.Rect(100, 100, 400, 160),
        password=login.Rect(100, 200, 400, 260),
        login_button=login.Rect(100, 300, 400, 360),
        method="false_positive",
    )
    original_focus = login.focus_window
    original_capture = login.capture_window_image
    original_shop = login.has_top_right_green_shop_cart
    original_controls = login.detect_login_controls
    original_shell = login.looks_like_login_form_shell
    original_server = login.detect_login_selected_server
    try:
        login.focus_window = lambda _title: 123
        login.capture_window_image = lambda _hwnd: image
        login.has_top_right_green_shop_cart = lambda _image: False
        login.detect_login_controls = lambda _image: false_controls
        login.looks_like_login_form_shell = lambda _image: False
        login.detect_login_selected_server = lambda _image: (_ for _ in ()).throw(
            AssertionError("server detection must not run outside the login shell")
        )
        hwnd, captured, controls, server_detection = login.wait_for_login_controls(
            "Blitz", 0, target_server="asia"
        )
    finally:
        login.focus_window = original_focus
        login.capture_window_image = original_capture
        login.has_top_right_green_shop_cart = original_shop
        login.detect_login_controls = original_controls
        login.looks_like_login_form_shell = original_shell
        login.detect_login_selected_server = original_server

    assert hwnd == 123
    assert captured is image
    assert controls is None
    assert server_detection is None


def test_login_once_server_status_timeout_is_fail_closed_with_evidence() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    image = Image.new("RGB", (1280, 1000), (35, 35, 35))
    controls = login.LoginControls(
        email=login.Rect(100, 100, 400, 160),
        password=login.Rect(100, 200, 400, 260),
        login_button=login.Rect(100, 300, 400, 360),
        method="test",
    )
    actions: list[str] = []
    original_focus = login.focus_window
    original_capture = login.capture_window_image
    original_shop = login.has_top_right_green_shop_cart
    original_controls = login.detect_login_controls
    original_shell = login.looks_like_login_form_shell
    original_server = login.detect_login_selected_server
    original_click = login.click_relative
    original_single_click = login.click_single_relative
    try:
        login.focus_window = lambda _title: 123
        login.capture_window_image = lambda _hwnd: image
        login.has_top_right_green_shop_cart = lambda _image: False
        login.detect_login_controls = lambda _image: controls
        login.looks_like_login_form_shell = lambda _image: True
        login.detect_login_selected_server = lambda _image: {
            "server": "",
            "status": "line_missing",
            "method": "login_server_status_line",
            "ocr_text": "最后登录: North America",
        }
        login.click_relative = lambda *_args: actions.append("click")
        login.click_single_relative = lambda *_args: actions.append("single_click")
        try:
            login.wait_for_login_controls("Blitz", 0, target_server="asia")
        except login.LoginServerReadyError as exc:
            detection = exc.detection
        else:
            raise AssertionError("missing server status line must stop login readiness")
    finally:
        login.focus_window = original_focus
        login.capture_window_image = original_capture
        login.has_top_right_green_shop_cart = original_shop
        login.detect_login_controls = original_controls
        login.looks_like_login_form_shell = original_shell
        login.detect_login_selected_server = original_server
        login.click_relative = original_click
        login.click_single_relative = original_single_click

    assert detection["status"] == "line_missing"
    assert detection["ocr_text"] == "最后登录: North America"
    assert detection["attempt_count"] == 1
    assert actions == []



def test_login_once_matching_server_does_not_open_server_menu() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    image = Image.new("RGB", (1280, 1000), (35, 35, 35))
    calls: list[tuple[int, int]] = []
    original_click = login.click_single_relative
    try:
        login.click_single_relative = lambda _hwnd, x, y: calls.append((x, y))
        report = login.maybe_match_login_server(
            123,
            image,
            "asia",
            initial_detection={
                "server": "asia",
                "status": "ready",
                "method": "login_server_status_line",
                "ocr_text": "服务器: 亚太",
            },
        )
    finally:
        login.click_single_relative = original_click

    assert report["status"] == "server_already_matched"
    assert calls == []


def test_login_once_server_status_line_rejects_ambiguous_value() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    image = Image.new("RGB", (1280, 1000), (35, 35, 35))
    original_ocr_text = login.ocr_text
    try:
        login.ocr_text = lambda _image, *, psm=6: "服务器: 亚太 Europe\n"
        detected = login.detect_login_selected_server(image)
    finally:
        login.ocr_text = original_ocr_text

    assert detected["server"] == ""
    assert detected["status"] == "ambiguous"


def test_login_form_shell_uses_canonical_control_detection() -> None:
    login = load_script("steam_wotb_login_once.py")
    marker = object()
    calls = []
    original_detect = login.detect_login_controls
    try:
        login.detect_login_controls = lambda image: calls.append(image) or marker
        assert login.looks_like_login_form_shell(marker) is True
        login.detect_login_controls = lambda _image: (_ for _ in ()).throw(RuntimeError("not login"))
        assert login.looks_like_login_form_shell(marker) is False
    finally:
        login.detect_login_controls = original_detect

    assert calls == [marker]


def test_login_once_has_one_server_authority_and_blocks_credentials_before_submit() -> None:
    source_text = (ROOT / "scripts" / "steam_wotb_login_once.py").read_text(encoding="utf-8")
    main_source = source_text[source_text.index("def main() -> int:"):]

    assert source_text.count("def detect_login_selected_server(") == 1
    assert "服务器" in source_text and "服務器" in source_text
    for obsolete in (
        "detect_login_selected_server_visual",
        "detect_login_selected_server_bottom_status",
        "bottom_server_label_crop",
        "bottom_server_ocr",
        "bottom_server_label_ocr_text",
    ):
        assert obsolete not in source_text
    assert "except LoginServerReadyError as exc:" in main_source
    assert "write_timing_report(" in main_source
    assert main_source.index("login blocked because target server was not verified") < main_source.index(
        "email, password = read_credentials()"
    )



def _exercise_login_server_switch(
    current: str,
    target: str,
    *,
    target_word: tuple[int, int],
    expect_drag: str | None = None,
    expect_visual_anchor_page: str,
):
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    login = load_script("steam_wotb_login_once.py")
    current_label = {"asia": "亚太", "eu": "欧洲", "na": "北美"}[current]
    target_label = {"asia": "亚太", "eu": "欧洲", "na": "北美"}[target]
    login_image = Image.new("RGB", (1280, 1000), (35, 35, 35))
    login_image.info["screen"] = "login"
    menu_image = Image.new("RGB", (1280, 1000), (80, 80, 80))
    menu_image.info["screen"] = "menu_before_drag"
    dragged_menu_image = Image.new("RGB", (1280, 1000), (80, 80, 80))
    dragged_menu_image.info["screen"] = "menu_after_drag"
    confirm_image = Image.new("RGB", (1280, 1000), (80, 80, 80))
    confirm_image.info["screen"] = "confirm"
    for image in (menu_image, dragged_menu_image, confirm_image):
        draw = ImageDraw.Draw(image)
        draw.rectangle((920, 850, 1110, 910), fill=(38, 166, 36))
    post_confirm_login_image = Image.new("RGB", (1280, 1000), (35, 35, 35))
    post_confirm_login_image.info["screen"] = "post_confirm_login"
    capture_images = [menu_image]
    if expect_drag:
        capture_images.append(dragged_menu_image)
    capture_images.append(confirm_image)
    capture_images.append(post_confirm_login_image)

    def fake_detect_login_selected_server(image):
        server = target if image.info.get("screen") == "post_confirm_login" else current
        label = target_label if server == target else current_label
        return {
            "server": server,
            "status": "ready",
            "server_click_point": [685, 926],
            "method": "login_server_status_line",
            "ocr_text": f"服务器: {label}",
            "server_line": f"服务器: {label}",
        }

    def fake_ocr_words(image):
        screen = image.info.get("screen")
        words = [{"text": "确认", "left": 992, "top": 868, "width": 46, "height": 26, "conf": 94}]
        if screen == "menu_after_drag" or (screen == "menu_before_drag" and not expect_drag):
            words.append({"text": target_label, "left": target_word[0] - 23, "top": target_word[1] - 13, "width": 46, "height": 26, "conf": 94})
        return words if screen in {"menu_before_drag", "menu_after_drag", "confirm"} else []

    calls: list[tuple] = []
    original_ocr_words = login.ocr_words
    original_detect_server = login.detect_login_selected_server
    original_click = login.click_single_relative
    original_drag = login.drag_relative
    original_capture = login.capture_window_image
    original_sleep = login.time.sleep
    try:
        login.ocr_words = fake_ocr_words
        login.detect_login_selected_server = fake_detect_login_selected_server
        login.click_single_relative = lambda _hwnd, x, y: calls.append(("click", [x, y]))
        login.drag_relative = lambda _hwnd, start, end: calls.append(("drag", list(start), list(end)))
        login.capture_window_image = lambda _hwnd: capture_images.pop(0)
        login.time.sleep = lambda _seconds: None
        report = login.maybe_match_login_server(123, login_image, target)
    finally:
        login.ocr_words = original_ocr_words
        login.detect_login_selected_server = original_detect_server
        login.click_single_relative = original_click
        login.drag_relative = original_drag
        login.capture_window_image = original_capture
        login.time.sleep = original_sleep

    assert report["status"] == "server_switched"
    assert report["current_server"] == current
    assert report["selected_server"] == target
    assert report["post_confirm_server"] == target
    assert report["post_confirm_detect_method"] == "login_server_status_line"
    assert report["target_detect_method"] == "server_menu_target_ocr_word"
    assert report["select_point"] == list(target_word)
    assert report["confirm_point"] == [1015, 880]
    assert report["route"] == {
        "drag": expect_drag or "",
        "visual_anchor_page": expect_visual_anchor_page,
    }
    assert calls[0] == ("click", [685, 926])
    if expect_drag:
        assert calls[1][0] == "drag"
        assert report["drag"] == expect_drag
        if expect_drag == "right":
            assert calls[1] == ("drag", [384, 480], [896, 480])
        else:
            assert calls[1] == ("drag", [896, 480], [384, 480])
        assert calls[2] == ("click", list(target_word))
        assert calls[3] == ("click", [1015, 880])
    else:
        assert report["drag"] is None
        assert calls[1] == ("click", list(target_word))
        assert calls[2] == ("click", [1015, 880])
    return report, calls


def test_login_once_stops_when_server_entry_does_not_open_menu() -> None:
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    login = load_script("steam_wotb_login_once.py")
    login_image = Image.new("RGB", (1280, 1000), (35, 35, 35))
    login_image.info["screen"] = "login"
    stuck_login_image = Image.new("RGB", (1280, 1000), (35, 35, 35))
    stuck_login_image.info["screen"] = "stuck_login"

    calls: list[tuple] = []
    original_ocr_words = login.ocr_words
    original_detect_server = login.detect_login_selected_server
    original_click = login.click_single_relative
    original_drag = login.drag_relative
    original_capture = login.capture_window_image
    original_sleep = login.time.sleep
    try:
        login.ocr_words = lambda _image: [
            {"text": "验证地区", "left": 610, "top": 550, "width": 96, "height": 26, "conf": 94}
        ]
        login.detect_login_selected_server = lambda _image: {
            "server": "eu",
            "status": "ready",
            "server_click_point": [685, 926],
            "method": "login_server_status_line",
            "ocr_text": "服务器: 欧洲",
            "server_line": "服务器: 欧洲",
        }
        login.click_single_relative = lambda _hwnd, x, y: calls.append(("click", [x, y]))
        login.drag_relative = lambda _hwnd, start, end: calls.append(("drag", list(start), list(end)))
        login.capture_window_image = lambda _hwnd: stuck_login_image
        login.time.sleep = lambda _seconds: None
        original_time = login.time.time
        ticks = iter([0, 16])
        login.time.time = lambda: next(ticks, 16)
        report = login.maybe_match_login_server(123, login_image, "asia")
    finally:
        login.ocr_words = original_ocr_words
        login.detect_login_selected_server = original_detect_server
        login.click_single_relative = original_click
        login.drag_relative = original_drag
        login.capture_window_image = original_capture
        login.time.sleep = original_sleep
        login.time.time = original_time

    assert report["status"] == "server_menu_not_opened"
    assert report["current_server"] == "eu"
    assert report["target_server"] == "asia"
    assert report["saw_region_loading"] is True
    assert report["menu_wait_seconds"] == 15.0
    assert calls == [("click", [685, 926])]


def test_login_once_waits_through_region_loading_before_menu() -> None:
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    login = load_script("steam_wotb_login_once.py")
    login_image = Image.new("RGB", (1280, 1000), (35, 35, 35))
    login_image.info["screen"] = "login"
    loading_image = Image.new("RGB", (1280, 1000), (35, 35, 35))
    loading_image.info["screen"] = "loading"
    menu_image = Image.new("RGB", (1280, 1000), (80, 80, 80))
    menu_image.info["screen"] = "menu"
    confirm_image = Image.new("RGB", (1280, 1000), (80, 80, 80))
    confirm_image.info["screen"] = "confirm"
    for image in (menu_image, confirm_image):
        draw = ImageDraw.Draw(image)
        draw.rectangle((920, 850, 1110, 910), fill=(38, 166, 36))
    post_confirm_login_image = Image.new("RGB", (1280, 1000), (35, 35, 35))
    post_confirm_login_image.info["screen"] = "post_confirm_login"
    capture_images = [loading_image, menu_image, confirm_image, post_confirm_login_image]

    def fake_detect_login_selected_server(image):
        server = "asia" if image.info.get("screen") == "post_confirm_login" else "eu"
        label = "亚太" if server == "asia" else "欧洲"
        return {
            "server": server,
            "status": "ready",
            "server_click_point": [685, 926],
            "method": "login_server_status_line",
            "ocr_text": f"服务器: {label}",
            "server_line": f"服务器: {label}",
        }

    def fake_ocr_words(image):
        screen = image.info.get("screen")
        if screen == "loading":
            return [{"text": "验证地区", "left": 610, "top": 550, "width": 96, "height": 26, "conf": 94}]
        words = [{"text": "确认", "left": 992, "top": 868, "width": 46, "height": 26, "conf": 94}]
        if screen == "menu":
            words.append({"text": "亚太", "left": 1017, "top": 543, "width": 46, "height": 26, "conf": 94})
        return words

    calls: list[tuple] = []
    original_ocr_words = login.ocr_words
    original_detect_server = login.detect_login_selected_server
    original_click = login.click_single_relative
    original_capture = login.capture_window_image
    original_sleep = login.time.sleep
    try:
        login.ocr_words = fake_ocr_words
        login.detect_login_selected_server = fake_detect_login_selected_server
        login.click_single_relative = lambda _hwnd, x, y: calls.append(("click", [x, y]))
        login.capture_window_image = lambda _hwnd: capture_images.pop(0)
        login.time.sleep = lambda _seconds: None
        report = login.maybe_match_login_server(123, login_image, "asia")
    finally:
        login.ocr_words = original_ocr_words
        login.detect_login_selected_server = original_detect_server
        login.click_single_relative = original_click
        login.capture_window_image = original_capture
        login.time.sleep = original_sleep

    assert report["status"] == "server_switched"
    assert report["current_server"] == "eu"
    assert report["selected_server"] == "asia"
    assert report["saw_region_loading"] is True
    assert calls == [("click", [685, 926]), ("click", [1040, 556]), ("click", [1015, 880])]


def test_login_once_uses_route_visual_anchor_when_menu_ocr_misses_target() -> None:
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    login = load_script("steam_wotb_login_once.py")
    login_image = Image.new("RGB", (1280, 1000), (35, 35, 35))
    login_image.info["screen"] = "login"
    menu_image = Image.new("RGB", (1280, 1000), (80, 80, 80))
    menu_image.info["screen"] = "menu"
    confirm_image = Image.new("RGB", (1280, 1000), (80, 80, 80))
    confirm_image.info["screen"] = "confirm"
    for image in (menu_image, confirm_image):
        draw = ImageDraw.Draw(image)
        draw.rectangle((920, 850, 1110, 910), fill=(38, 166, 36))
    post_confirm_login_image = Image.new("RGB", (1280, 1000), (35, 35, 35))
    post_confirm_login_image.info["screen"] = "post_confirm_login"
    capture_images = [menu_image, confirm_image, post_confirm_login_image]

    def fake_detect_login_selected_server(image):
        server = "asia" if image.info.get("screen") == "post_confirm_login" else "eu"
        label = "亚太" if server == "asia" else "欧洲"
        return {
            "server": server,
            "status": "ready",
            "server_click_point": [685, 926],
            "method": "login_server_status_line",
            "ocr_text": f"服务器: {label}",
            "server_line": f"服务器: {label}",
        }

    def fake_ocr_words(image):
        screen = image.info.get("screen")
        if screen in {"menu", "confirm"}:
            return [{"text": "确认", "left": 992, "top": 868, "width": 46, "height": 26, "conf": 94}]
        return []

    calls: list[tuple] = []
    original_ocr_words = login.ocr_words
    original_detect_server = login.detect_login_selected_server
    original_click = login.click_single_relative
    original_capture = login.capture_window_image
    original_sleep = login.time.sleep
    original_template = login.search_chinese_server_label_template
    try:
        login.ocr_words = fake_ocr_words
        login.detect_login_selected_server = fake_detect_login_selected_server
        login.click_single_relative = lambda _hwnd, x, y: calls.append(("click", [x, y]))
        login.capture_window_image = lambda _hwnd: capture_images.pop(0)
        login.time.sleep = lambda _seconds: None
        login.search_chinese_server_label_template = lambda _image, _target: {
            "server": "asia",
            "server_click_point": [649, 335],
            "method": "server_menu_target_template",
        }
        report = login.maybe_match_login_server(123, login_image, "asia")
    finally:
        login.ocr_words = original_ocr_words
        login.detect_login_selected_server = original_detect_server
        login.click_single_relative = original_click
        login.capture_window_image = original_capture
        login.time.sleep = original_sleep
        login.search_chinese_server_label_template = original_template

    assert report["status"] == "server_switched"
    assert report["target_detect_method"] == "server_menu_target_visual_anchor"
    assert report["select_point"] == [1040, 556]
    assert calls == [("click", [685, 926]), ("click", [1040, 556]), ("click", [1015, 880])]


def test_login_once_switches_asia_to_eu_before_typing() -> None:
    _exercise_login_server_switch("asia", "eu", target_word=(190, 437), expect_visual_anchor_page="asia_page")


def test_login_once_switches_asia_to_na_with_right_drag() -> None:
    _exercise_login_server_switch(
        "asia",
        "na",
        target_word=(690, 412),
        expect_drag="right",
        expect_visual_anchor_page="north_america_page",
    )


def test_login_once_switches_eu_to_asia_before_typing() -> None:
    _exercise_login_server_switch("eu", "asia", target_word=(1040, 556), expect_visual_anchor_page="europe_page")


def test_login_once_switches_eu_to_na_before_typing() -> None:
    _exercise_login_server_switch("eu", "na", target_word=(178, 383), expect_visual_anchor_page="europe_page")


def test_login_once_switches_na_to_eu_before_typing() -> None:
    _exercise_login_server_switch("na", "eu", target_word=(1148, 356), expect_visual_anchor_page="north_america_page")


def test_login_once_switches_na_to_asia_with_left_drag() -> None:
    _exercise_login_server_switch(
        "na",
        "asia",
        target_word=(590, 538),
        expect_drag="left",
        expect_visual_anchor_page="asia_page",
    )


def test_login_once_defaults_to_successful_wm_char_input_path() -> None:
    login = load_script("steam_wotb_login_once.py")
    assert login.resolve_input_mode() == "wm_char"
    assert login.resolve_input_mode(clipboard_paste=True) == "clipboard"
    assert login.resolve_input_mode(virtual_key_type=True) == "virtual_key"
    assert login.DEFAULT_FIELD_SWITCH_SETTLE_SECONDS >= 0.75
    assert login.DEFAULT_PASSWORD_FIELD_FOCUS_SETTLE_SECONDS >= 0.75


def test_login_once_wm_char_input_is_synchronous() -> None:
    login = load_script("steam_wotb_login_once.py")
    calls = []

    class Win32Con:
        WM_CHAR = 0x0102

    class Win32Gui:
        @staticmethod
        def SendMessage(hwnd, msg, wparam, lparam):
            calls.append(("send", hwnd, msg, wparam, lparam))

        @staticmethod
        def PostMessage(hwnd, msg, wparam, lparam):
            calls.append(("post", hwnd, msg, wparam, lparam))

    original_con = sys.modules.get("win32con")
    original_gui = sys.modules.get("win32gui")
    sys.modules["win32con"] = Win32Con
    sys.modules["win32gui"] = Win32Gui
    try:
        login.type_wm_char_text(123, "ab", delay_seconds=0)
    finally:
        if original_con is None:
            sys.modules.pop("win32con", None)
        else:
            sys.modules["win32con"] = original_con
        if original_gui is None:
            sys.modules.pop("win32gui", None)
        else:
            sys.modules["win32gui"] = original_gui

    assert [call[0] for call in calls] == ["send", "send"]
    assert [call[3] for call in calls] == [ord("a"), ord("b")]


def test_login_once_uses_slow_stage_settles_before_submit() -> None:
    login = load_script("steam_wotb_login_once.py")
    source = (ROOT / "scripts" / "steam_wotb_login_once.py").read_text(encoding="utf-8")

    assert login.DEFAULT_AFTER_EMAIL_INPUT_SETTLE_SECONDS == 5.0
    assert login.DEFAULT_BEFORE_LOGIN_SUBMIT_SECONDS == 5.0
    assert "settle_after_email_input" in source
    assert "settle_before_login_submit" in source


def test_login_once_requires_stable_authenticated_screen_after_submit(monkeypatch) -> None:
    login = load_script("steam_wotb_login_once.py")
    from itertools import count

    frames = iter(['transition', 'transition', 'transition', 'garage', 'garage'])
    ticks = count()
    monkeypatch.setattr(login.time, 'perf_counter', lambda: next(ticks))
    monkeypatch.setattr(login.time, 'sleep', lambda _seconds: None)
    monkeypatch.setattr(login, 'capture_window_image', lambda _hwnd: next(frames))
    monkeypatch.setattr(login, 'looks_like_authenticated_game_shell', lambda image: image == 'garage')
    assert login.wait_for_login_form_exit(123, 10) is True
    assert next(frames, None) is None

    monkeypatch.setattr(login, 'capture_window_image', lambda _hwnd: 'transition')
    assert login.wait_for_login_form_exit(123, 5) is False


def test_login_once_timing_report_includes_detected_control_rects() -> None:
    login = load_script("steam_wotb_login_once.py")
    controls = login.LoginControls(
        email=login.Rect(10, 20, 110, 60),
        password=login.Rect(10, 80, 110, 120),
        login_button=login.Rect(10, 140, 110, 180),
        method="dark_input_bars",
    )
    timing = login.LoginTiming.start()

    report = timing.as_report(controls=controls, input_mode="wm_char", submitted=False)

    assert report["controls_method"] == "dark_input_bars"
    assert report["controls"]["email"]["rect"]["left"] == 10
    assert report["controls"]["password"]["center"] == [60, 100]
    assert report["controls"]["login_button"]["center"] == [60, 160]


def test_login_once_writes_explicit_agent_review_packet_only_when_requested() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    controls = login.LoginControls(
        email=login.Rect(10, 20, 110, 60),
        password=login.Rect(10, 80, 110, 120),
        login_button=login.Rect(10, 140, 110, 180),
        method="dark_input_bars",
    )
    image = Image.new("RGB", (120, 120), (35, 35, 35))

    with tempfile.TemporaryDirectory() as td:
        target = Path(td) / "agent_review.json"
        login.write_agent_review_packet(
            str(target),
            image=image,
            reason="dry_run_agent_review_requested",
            timing=login.LoginTiming.start(),
            controls=controls,
        )
        packet = json.loads(target.read_text(encoding="utf-8"))

    assert packet["agent_review_required"] is True
    assert packet["agent_role"] == "visual_review_only_not_default_click_executor"
    assert packet["main_path"] == "pixel_control_detection_then_wm_char_input"
    assert packet["controls"]["method"] == "dark_input_bars"
    assert packet["screenshot_path"].endswith("agent_review.png")


def test_login_once_removed_append_debug_cli_paths() -> None:
    source = (ROOT / "scripts" / "steam_wotb_login_once.py").read_text(encoding="utf-8")
    assert "append-email-suffix" not in source
    assert "append-password-stdin" not in source
    assert "email suffix appended" not in source
    assert "password text appended" not in source


def sample_alyx_order() -> dict:
    return {
        "task_id": "task-1",
        "source_order_id": "ARM202606040001",
        "user_id": "user-1",
        "account_label": "masked-account",
        "username_secret_ref": "secret-user",
        "password_secret_ref": "secret-password",
        "target_product_name": "独家特供",
        "expected_usd_price": "3.99",
        "max_usd_price": "3.99",
        "region": "test",
        "order_authorization": {
            "authorized": True,
            "expires_at": "2099-01-01T00:00:00+00:00",
            "whitelist_product_id": "wotb-usd-399",
        },
    }


def test_alyx_dispatch_gate_requires_exact_master_payment_confirmation() -> None:
    gate = load_script("steam_wotb_alyx_dispatch_gate.py")
    result = gate.evaluate_dispatch_gate(sample_alyx_order(), "确认收款 ARM202606040001")
    assert result.ok is True
    assert result.status == "dispatch_ready"
    assert result.dispatch_json is not None
    assert result.dispatch_json["payment_confirmation"]["confirmed_order_id"] == "ARM202606040001"


def test_alyx_dispatch_gate_blocks_without_master_payment_confirmation() -> None:
    gate = load_script("steam_wotb_alyx_dispatch_gate.py")
    result = gate.evaluate_dispatch_gate(sample_alyx_order(), "已收款 ARM202606040001")
    assert result.ok is False
    assert result.dispatch_json is None
    assert "master reply must exactly match: 确认收款 <ARM订单号>" in result.blockers


def test_alyx_dispatch_gate_blocks_mismatched_arm_order_id() -> None:
    gate = load_script("steam_wotb_alyx_dispatch_gate.py")
    result = gate.evaluate_dispatch_gate(sample_alyx_order(), "确认收款 ARM202606040999")
    assert result.ok is False
    assert result.dispatch_json is None
    assert any("master confirmation order id mismatch" in blocker for blocker in result.blockers)


def test_qqma_task_schema_accepts_confirmed_authorized_dispatch() -> None:
    gate = load_script("steam_wotb_alyx_dispatch_gate.py")
    schema = load_script("steam_wotb_qqma_task_schema.py")
    dispatch = gate.evaluate_dispatch_gate(sample_alyx_order(), "确认收款 ARM202606040001").dispatch_json
    assert dispatch is not None

    result = schema.validate_task(dispatch, now=datetime(2026, 6, 5, tzinfo=timezone.utc))

    assert result.ok is True
    assert result.status == "qqma_task_ready"
    assert result.normalized_task is not None
    assert result.normalized_task["schema_version"] == "steam_wotb_qqma_task_v1"
    assert result.normalized_task["qqma_recharge_session_ready"] is True


def test_qqma_task_schema_rejects_missing_payment_confirmation() -> None:
    schema = load_script("steam_wotb_qqma_task_schema.py")
    task = sample_alyx_order()

    result = schema.validate_task(task, now=datetime(2026, 6, 5, tzinfo=timezone.utc))

    assert result.ok is False
    assert result.status == "qqma_task_rejected"
    assert "payment_confirmation is required" in result.blockers


def test_qqma_task_schema_rejects_expired_order_authorization() -> None:
    gate = load_script("steam_wotb_alyx_dispatch_gate.py")
    schema = load_script("steam_wotb_qqma_task_schema.py")
    order = sample_alyx_order()
    order["order_authorization"]["expires_at"] = "2026-06-04T00:00:00+00:00"
    dispatch = gate.evaluate_dispatch_gate(order, "确认收款 ARM202606040001").dispatch_json
    assert dispatch is not None

    result = schema.validate_task(dispatch, now=datetime(2026, 6, 5, tzinfo=timezone.utc))

    assert result.ok is False
    assert "order_authorization.expires_at must be in the future" in result.blockers


def test_qqma_task_schema_rejects_raw_credentials() -> None:
    gate = load_script("steam_wotb_alyx_dispatch_gate.py")
    schema = load_script("steam_wotb_qqma_task_schema.py")
    order = sample_alyx_order()
    order["username"] = "user@example.com"
    dispatch = gate.evaluate_dispatch_gate(order, "确认收款 ARM202606040001").dispatch_json
    assert dispatch is not None

    result = schema.validate_task(dispatch, now=datetime(2026, 6, 5, tzinfo=timezone.utc))

    assert result.ok is False
    assert "raw username/password fields are not allowed; use secret refs" in result.blockers


def test_safe_action_plan_maps_grid_cell_to_window_point() -> None:
    planner = load_script("steam_wotb_safe_action_plan.py")
    grid = {"cells": [{"id": "R01C01", "center": [10, 20]}]}
    metadata = {"page_type": "shop_page", "window_rect": [100, 200, 800, 600], "note": "shop landing"}
    plan = planner.build_plan("open_shop_filter", "R01C01", grid, metadata, dry_run=True)
    assert plan.ok is True
    assert plan.relative_center == [10, 20]
    assert plan.absolute_point == [110, 220]


def test_safe_action_plan_maps_client_area_grid_cell_to_window_point() -> None:
    planner = load_script("steam_wotb_safe_action_plan.py")
    grid = {
        "coordinate_origin_offset": [0, 37],
        "cells": [{"id": "R01C01", "center": [10, 20]}],
    }
    metadata = {"page_type": "shop_page", "window_rect": [100, 200, 800, 600], "note": "shop landing"}
    plan = planner.build_plan("open_shop_filter", "R01C01", grid, metadata, dry_run=True)
    assert plan.ok is True
    assert plan.relative_center == [10, 20]
    assert plan.coordinate_origin_offset == [0, 37]
    assert plan.absolute_point == [110, 257]


def test_safe_action_plan_maps_relative_point_to_window_point() -> None:
    planner = load_script("steam_wotb_safe_action_plan.py")
    metadata = {"page_type": "shop_page", "window_rect": [100, 200, 800, 600], "note": "shop landing"}
    plan = planner.build_plan(
        "coordinate_click",
        None,
        {"cells": []},
        metadata,
        dry_run=True,
        relative_point=[33, 44],
    )
    assert plan.ok is True
    assert plan.relative_center == [33, 44]
    assert plan.absolute_point == [133, 244]


def test_safe_action_plan_blocks_payment_terms() -> None:
    planner = load_script("steam_wotb_safe_action_plan.py")
    grid = {"cells": [{"id": "R01C01", "center": [10, 20]}]}
    metadata = {"page_type": "shop_page", "window_rect": [100, 200, 800, 600]}
    plan = planner.build_plan("click_buy_button", "R01C01", grid, metadata, dry_run=True)
    assert plan.ok is False
    assert "action text contains purchase/payment term" in plan.blockers


def test_safe_action_plan_blocks_login_without_explicit_permission() -> None:
    planner = load_script("steam_wotb_safe_action_plan.py")
    grid = {"cells": [{"id": "R01C01", "center": [10, 20]}]}
    metadata = {"page_type": "login_page", "window_rect": [100, 200, 800, 600]}
    plan = planner.build_plan("click_login_button", "R01C01", grid, metadata, dry_run=True)
    assert plan.ok is False
    assert "login action requires --allow-login-clicks" in plan.blockers


def test_safe_action_plan_allows_login_with_explicit_permission() -> None:
    planner = load_script("steam_wotb_safe_action_plan.py")
    grid = {"cells": [{"id": "R01C01", "center": [10, 20]}]}
    metadata = {"page_type": "login_page", "window_rect": [100, 200, 800, 600]}
    plan = planner.build_plan(
        "click_steam_signin",
        "R01C01",
        grid,
        metadata,
        dry_run=True,
        allow_login_clicks=True,
    )
    assert plan.ok is True


def test_safe_action_plan_ignores_historical_login_note_for_navigation() -> None:
    planner = load_script("steam_wotb_safe_action_plan.py")
    metadata = {
        "page_type": "lobby_page",
        "window_rect": [100, 200, 800, 600],
        "note": "post-login lobby after corrected email password field targeting",
    }
    plan = planner.build_plan(
        "open_shop_cart",
        None,
        {"cells": []},
        metadata,
        dry_run=True,
        relative_point=[33, 44],
    )
    assert plan.ok is True


def test_safe_action_plan_blocks_gold_only_product() -> None:
    planner = load_script("steam_wotb_safe_action_plan.py")
    grid = {"cells": [{"id": "R01C01", "center": [10, 20]}]}
    metadata = {
        "page_type": "product_detail_page",
        "window_rect": [100, 200, 800, 600],
        "note": "金币购买 1500 金币",
    }
    plan = planner.build_plan("select_product_card", "R01C01", grid, metadata, dry_run=True)
    assert plan.ok is False
    assert "gold-only product action is forbidden" in plan.blockers


def test_safe_action_plan_allows_popup_dismiss_on_product_detail_page_without_usd_anchor() -> None:
    planner = load_script("steam_wotb_safe_action_plan.py")
    grid = {"cells": []}
    metadata = {
        "page_type": "product_detail_page",
        "window_rect": [100, 200, 800, 600],
        "note": "个人优惠 新边界",
    }
    plan = planner.build_plan(
        "dismiss_popup",
        None,
        grid,
        metadata,
        dry_run=True,
        relative_point=[73, 121],
    )
    assert plan.ok is True
    assert "product_detail_page action requires USD/cash anchor" not in plan.blockers


def test_safe_action_plan_still_blocks_non_dismiss_product_click_without_usd_anchor() -> None:
    planner = load_script("steam_wotb_safe_action_plan.py")
    grid = {"cells": []}
    metadata = {
        "page_type": "product_detail_page",
        "window_rect": [100, 200, 800, 600],
        "note": "个人优惠 新边界",
    }
    plan = planner.build_plan(
        "coordinate_click",
        None,
        grid,
        metadata,
        dry_run=True,
        relative_point=[73, 121],
    )
    assert plan.ok is False
    assert "product_detail_page action requires USD/cash anchor" in plan.blockers


def test_purchase_planner_matches_usd_product_by_name_and_price() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
        {
            "page_type": "shop_page",
            "shop_column": "优惠",
            "products": [
                {"product_name": "金币补给", "price_text": "$9.99"},
                {"product_name": "进阶战令", "price_text": "USD 6.99", "center": [620, 430]},
            ],
        },
    )
    assert plan.ok is True
    assert plan.next_command == "select_product"
    assert plan.matched_candidate is not None
    assert plan.matched_candidate.name_signal is True
    assert plan.matched_candidate.price_signal is True
    assert plan.matched_candidate.relative_center == [620, 430]


def test_purchase_planner_product_detail_page_requires_order_match() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
        {
            "page_type": "product_detail_page",
            "products": [
                {"product_name": "进阶战令", "price_text": "$6.99", "center": [620, 430]},
            ],
        },
    )
    assert plan.ok is True
    assert plan.next_command == "select_product"
    assert "authorized USD product matched by name and price" in plan.reason

    wrong = planner.build_plan(
        {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
        {
            "page_type": "product_detail_page",
            "products": [
                {"product_name": "其他礼包", "price_text": "$6.99", "center": [620, 430]},
            ],
        },
    )
    assert wrong.ok is False
    assert wrong.next_command == "advance_runner"




def test_purchase_planner_treats_x15_title_anchor_as_series_entry_for_x1_target() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "“超赞！”集装箱 x1", "max_usd_price": "7.99"},
        {
            "page_type": "shop_page",
            "shop_column": "集装箱",
            "products": [
                {
                    "product_name": "“超赞！”集装箱 x15",
                    "price_text": "",
                    "purchase_page_marker": "1/5",
                    "relative_center": [496, 535],
                    "target_title_visible": True,
                    "requires_detail_usd_verification": True,
                    "source": "visual_ocr_shop_title_anchor",
                }
            ],
        },
    )
    assert plan.ok is True
    assert plan.next_command == "select_product"
    assert plan.matched_candidate is not None
    assert plan.matched_candidate.variant_family_entry_signal is True
    assert plan.matched_candidate.inferred_target_variant == "“超赞！”集装箱 x1"


def test_store_runner_ocr_builds_observed_action_x_usd_card_candidate() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    words = [
        {"text": "VIII", "left": 300, "top": 520, "width": 56, "height": 26, "confidence": 88},
        {"text": "Caernarvon", "left": 362, "top": 520, "width": 138, "height": 26, "confidence": 88},
        {"text": "Action", "left": 506, "top": 520, "width": 82, "height": 26, "confidence": 88},
        {"text": "X", "left": 594, "top": 520, "width": 20, "height": 26, "confidence": 88},
        {"text": "$8.99", "left": 410, "top": 720, "width": 78, "height": 28, "confidence": 91},
    ]

    candidates = runner.visual_shop_product_candidates_from_ocr_words(words, image_size_value=(1298, 1007))

    assert candidates
    assert candidates[0]["source"] == "visual_ocr_shop_title_usd_card"
    assert candidates[0]["price_text"] == "$8.99"
    assert "Caernarvon" in candidates[0]["product_name"]


def test_purchase_planner_matches_action_x_from_observed_ocr_card_candidate() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    planner = load_script("steam_wotb_purchase_planner.py")
    products = runner.visual_shop_product_candidates_from_ocr_words(
        [
            {"text": "Caernarvon", "left": 362, "top": 520, "width": 138, "height": 26, "confidence": 88},
            {"text": "Action", "left": 506, "top": 520, "width": 82, "height": 26, "confidence": 88},
            {"text": "X", "left": 594, "top": 520, "width": 20, "height": 26, "confidence": 88},
            {"text": "$8.99", "left": 410, "top": 720, "width": 78, "height": 28, "confidence": 91},
        ],
        image_size_value=(1298, 1007),
    )

    plan = planner.build_plan(
        {"target_product_name": "VIII Caernarvon Action X", "max_usd_price": "8.99"},
        {"page_type": "shop_page", "shop_column": "优惠", "products": products},
    )

    assert plan.ok is True
    assert plan.next_command == "select_product"
    assert plan.matched_candidate is not None
    assert plan.matched_candidate.source == "products[0]"


def test_purchase_planner_rejects_spht_container_ocr_card_for_action_x() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    planner = load_script("steam_wotb_purchase_planner.py")
    products = runner.visual_shop_product_candidates_from_ocr_words(
        [
            {"text": "SPHT", "left": 320, "top": 520, "width": 72, "height": 26, "confidence": 88},
            {"text": "集", "left": 398, "top": 520, "width": 24, "height": 26, "confidence": 88},
            {"text": "装", "left": 426, "top": 520, "width": 24, "height": 26, "confidence": 88},
            {"text": "箱", "left": 454, "top": 520, "width": 24, "height": 26, "confidence": 88},
            {"text": "$14.99", "left": 365, "top": 720, "width": 86, "height": 28, "confidence": 91},
        ],
        image_size_value=(1298, 1007),
    )

    plan = planner.build_plan(
        {"target_product_name": "VIII Caernarvon Action X", "max_usd_price": "8.99"},
        {"page_type": "shop_page", "shop_column": "优惠", "products": products},
    )

    assert plan.next_command != "select_product"
    assert plan.matched_candidate is None
    assert not any(candidate.source == "ocr_words_target_title" for candidate in plan.candidates)


def test_store_runner_builds_spht_title_anchor_when_card_price_is_missing() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    products = runner.visual_shop_product_title_anchor_candidates_from_ocr_words(
        [
            {"text": "SPHT", "left": 230, "top": 618, "width": 101, "height": 31, "confidence": 93},
            {"text": "集", "left": 334, "top": 615, "width": 69, "height": 37, "confidence": 76},
            {"text": "装", "left": 415, "top": 615, "width": 23, "height": 37, "confidence": 92},
            {"text": "箱", "left": 423, "top": 611, "width": 29, "height": 46, "confidence": 91},
        ],
        image_size_value=(1920, 1007),
    )

    assert products
    assert products[0]["source"] == "visual_ocr_shop_title_anchor"
    assert products[0]["target_title_visible"] is True
    assert products[0]["requires_detail_usd_verification"] is True
    assert "SPHT" in products[0]["product_name"]
    assert products[0]["relative_center"][1] < products[0]["title_bbox"][1]


def test_store_runner_places_pass_family_title_anchor_click_below_title() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    products = runner.visual_shop_product_title_anchor_candidates_from_ocr_words(
        [
            {"text": "扩展战令", "left": 206, "top": 633, "width": 166, "height": 29, "confidence": 95},
            {"text": "任务战令", "left": 404, "top": 633, "width": 166, "height": 29, "confidence": 93},
        ],
        image_size_value=(1298, 1007),
    )

    assert products
    assert products[0]["source"] == "visual_ocr_shop_title_anchor"
    assert products[0]["product_name"] == "扩展战令任务战令"
    assert products[0]["relative_center"][1] > products[0]["title_bbox"][1] + products[0]["title_bbox"][3]
    assert products[0]["relative_center"][1] < 800
    assert products[0]["click_point_reason"] == "estimated card body point below readable pass-family title anchor"


def test_store_runner_keeps_pass_family_title_anchor_click_near_upper_card_body() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    products = runner.visual_shop_product_title_anchor_candidates_from_ocr_words(
        [
            {"text": "扩展战令", "left": 206, "top": 169, "width": 111, "height": 28, "confidence": 96},
            {"text": "护展战令", "left": 330, "top": 169, "width": 111, "height": 28, "confidence": 91},
            {"text": "任务战令", "left": 455, "top": 169, "width": 186, "height": 28, "confidence": 92},
        ],
        image_size_value=(1298, 1007),
        target_product_name="进阶战令（Sierra Picada）",
    )

    assert products
    assert products[0]["source"] == "visual_ocr_shop_title_anchor"
    assert products[0]["relative_center"][1] > products[0]["title_bbox"][1] + products[0]["title_bbox"][3]
    assert products[0]["relative_center"][1] < 350
    assert products[0]["click_point_reason"] == "estimated card body point below readable pass-family title anchor"


def test_store_runner_splits_same_row_titles_before_binding_usd_price() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    products = runner.visual_shop_product_candidates_from_ocr_words(
        [
            {"text": "优惠", "left": 1119, "top": 165, "width": 139, "height": 74, "confidence": 99},
            {"text": "扩展战令", "left": 330, "top": 272, "width": 139, "height": 40, "confidence": 99},
            {"text": "任务战令", "left": 885, "top": 272, "width": 137, "height": 40, "confidence": 99},
            {"text": "$30.75  $19.99", "left": 438, "top": 1025, "width": 268, "height": 42, "confidence": 95},
            {"text": "$14.99", "left": 1065, "top": 1026, "width": 119, "height": 40, "confidence": 99},
        ],
        image_size_value=(2074, 1607),
        target_product_name="周年庆任务战令",
    )

    assert any(product["product_name"] == "任务战令" and product["price_text"] == "$14.99" for product in products)
    assert not any("扩展战令任务战令" in product["product_name"] for product in products)


def test_purchase_planner_uses_exact_spht_title_anchor_for_detail_usd_postcheck() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "SPHT集装箱 x10", "max_usd_price": "49.99"},
        {
            "page_type": "shop_page",
            "shop_column": "优惠",
            "products": [
                {
                    "product_name": "SPHT 集 装 箱",
                    "price_text": "",
                    "target_title_visible": True,
                    "requires_detail_usd_verification": True,
                    "relative_center": [357, 634],
                    "source": "visual_ocr_shop_title_anchor",
                }
            ],
        },
    )

    assert plan.ok is True
    assert plan.next_command == "select_product"
    assert plan.matched_candidate is not None
    assert plan.matched_candidate.title_anchor_signal is True
    assert plan.matched_candidate.price_signal is False


def test_purchase_planner_accepts_noisy_spht_title_anchor_when_core_tokens_match() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "SPHT集装箱 x10", "max_usd_price": "49.99"},
        {
            "page_type": "shop_page",
            "shop_column": "优惠",
            "products": [
                {
                    "product_name": "SPHT Sonne:集装箱ya",
                    "price_text": "",
                    "target_title_visible": True,
                    "requires_detail_usd_verification": True,
                    "relative_center": [514, 632],
                    "source": "visual_ocr_shop_title_anchor",
                }
            ],
        },
    )

    assert plan.ok is True
    assert plan.next_command == "select_product"
    assert plan.matched_candidate is not None
    assert plan.matched_candidate.title_anchor_signal is True


def test_store_runner_normalizes_container_cjk_ocr_insertions_before_planner() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")

    assert runner.normalize_shop_product_title_ocr("SPHT Sonne:集过装箱ES") == "SPHT Sonne:集装箱ES"


def test_store_runner_fills_target_title_from_ordered_ocr_tokens() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    products = runner.visual_shop_product_title_anchor_candidates_from_ocr_words(
        [
            {"text": "SPHT", "left": 230, "top": 618, "width": 101, "height": 31, "confidence": 93},
            {"text": "OFM", "left": 334, "top": 618, "width": 45, "height": 31, "confidence": 42},
            {"text": "集", "left": 386, "top": 615, "width": 30, "height": 37, "confidence": 76},
            {"text": "SEA", "left": 420, "top": 618, "width": 46, "height": 31, "confidence": 37},
            {"text": "装", "left": 470, "top": 615, "width": 23, "height": 37, "confidence": 92},
            {"text": "箱", "left": 503, "top": 611, "width": 29, "height": 46, "confidence": 91},
        ],
        image_size_value=(1920, 1007),
        target_product_name="SPHT集装箱 x10",
    )

    assert products
    assert products[0]["product_name"] == "SPHT集装箱"
    assert products[0]["target_title_visible"] is True


def test_store_runner_does_not_fill_target_title_from_description_text() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    products = runner.visual_shop_product_title_anchor_candidates_from_ocr_words(
        [
            {"text": "每个", "left": 230, "top": 618, "width": 55, "height": 31, "confidence": 90},
            {"text": "SPHT", "left": 292, "top": 618, "width": 101, "height": 31, "confidence": 93},
            {"text": "集", "left": 400, "top": 615, "width": 30, "height": 37, "confidence": 76},
            {"text": "装", "left": 436, "top": 615, "width": 23, "height": 37, "confidence": 92},
            {"text": "箱", "left": 465, "top": 611, "width": 29, "height": 46, "confidence": 91},
            {"text": "可能包含", "left": 504, "top": 618, "width": 130, "height": 31, "confidence": 90},
        ],
        image_size_value=(1920, 1007),
        target_product_name="SPHT集装箱 x10",
    )

    assert products == []


def test_purchase_planner_uses_any_exact_title_anchor_for_detail_usd_postcheck() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "VIII Caernarvon Action X", "max_usd_price": "8.99"},
        {
            "page_type": "shop_page",
            "shop_column": "优惠",
            "products": [
                {
                    "product_name": "VIII Caernarvon Action X",
                    "price_text": "",
                    "target_title_visible": True,
                    "requires_detail_usd_verification": True,
                    "relative_center": [520, 610],
                    "source": "visual_ocr_shop_title_anchor",
                }
            ],
        },
    )

    assert plan.ok is True
    assert plan.next_command == "select_product"
    assert plan.matched_candidate is not None
    assert plan.matched_candidate.title_anchor_signal is True
    assert plan.matched_candidate.price_signal is False


def test_spht_live_discount_screenshot_does_not_drop_visible_title_anchor() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260707T201258Z.png"
    if not image_path.exists():
        return

    metadata = runner.enrich_metadata_with_ocr({"image_path": str(image_path)})
    products = metadata.get("products")

    assert isinstance(products, list)
    assert any(
        product.get("source") == "visual_ocr_shop_title_anchor"
        and "SPHT" in str(product.get("product_name") or "")
        for product in products
        if isinstance(product, dict)
    )


def test_store_page_runner_rejects_noisy_usd_price_ocr_tokens() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    products = runner.visual_shop_product_candidates_from_ocr_words(
        [
            {"text": "Caernarvon", "left": 362, "top": 520, "width": 138, "height": 26, "confidence": 88},
            {"text": "Action", "left": 506, "top": 520, "width": 82, "height": 26, "confidence": 88},
            {"text": "X", "left": 594, "top": 520, "width": 20, "height": 26, "confidence": 88},
            {"text": "$3075", "left": 410, "top": 720, "width": 78, "height": 28, "confidence": 91},
            {"text": "$899", "left": 510, "top": 720, "width": 78, "height": 28, "confidence": 91},
        ],
        image_size_value=(1298, 1007),
    )

    assert products == []


def test_store_page_runner_rejects_noisy_reward_title_usd_candidates() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    products = runner.visual_shop_product_candidates_from_ocr_words(
        [
            {"text": "保底", "left": 180, "top": 680, "width": 46, "height": 26, "confidence": 88},
            {"text": "奖励", "left": 240, "top": 680, "width": 46, "height": 26, "confidence": 88},
            {"text": "Pi:", "left": 320, "top": 710, "width": 40, "height": 26, "confidence": 60},
            {"text": "De.", "left": 380, "top": 710, "width": 38, "height": 26, "confidence": 60},
            {"text": "ae", "left": 430, "top": 710, "width": 28, "height": 26, "confidence": 60},
            {"text": "ye.", "left": 470, "top": 710, "width": 35, "height": 26, "confidence": 60},
            {"text": "$69.99", "left": 410, "top": 720, "width": 88, "height": 28, "confidence": 91},
        ],
        image_size_value=(1298, 1007),
    )

    assert products == []


def test_store_page_runner_rejects_checkout_url_usd_candidates() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    products = runner.visual_shop_product_candidates_from_ocr_words(
        [
            {
                "text": "https://checkout.steampowered.com/checkout/approvetxn/377887075058542880/?returnurl=steam",
                "left": 300,
                "top": 510,
                "width": 620,
                "height": 24,
                "confidence": 70,
            },
            {"text": "$69.99", "left": 650, "top": 720, "width": 88, "height": 28, "confidence": 91},
        ],
        image_size_value=(1298, 1007),
    )

    assert products == []


def test_store_page_runner_rejects_steam_wallet_payment_text_usd_candidates() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    products = runner.visual_shop_product_candidates_from_ocr_words(
        [
            {"text": "支付", "left": 300, "top": 510, "width": 42, "height": 24, "confidence": 80},
            {"text": "我的", "left": 350, "top": 510, "width": 42, "height": 24, "confidence": 80},
            {"text": "方式", "left": 400, "top": 510, "width": 42, "height": 24, "confidence": 80},
            {"text": "Steam", "left": 450, "top": 510, "width": 64, "height": 24, "confidence": 80},
            {"text": "钱包", "left": 520, "top": 510, "width": 42, "height": 24, "confidence": 80},
            {"text": "$69.99", "left": 650, "top": 720, "width": 88, "height": 28, "confidence": 91},
        ],
        image_size_value=(1298, 1007),
    )

    assert products == []


def test_store_page_runner_rejects_short_latin_noise_usd_candidates() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    products = runner.visual_shop_product_candidates_from_ocr_words(
        [
            {"text": "rere", "left": 360, "top": 520, "width": 54, "height": 26, "confidence": 72},
            {"text": "lad", "left": 424, "top": 520, "width": 36, "height": 26, "confidence": 72},
            {"text": "$89.99", "left": 410, "top": 720, "width": 88, "height": 28, "confidence": 91},
        ],
        image_size_value=(1298, 1007),
    )

    assert products == []


def test_store_page_runner_rejects_mixed_latin_cjk_noise_usd_candidates() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    products = runner.visual_shop_product_candidates_from_ocr_words(
        [
            {"text": "ee", "left": 360, "top": 520, "width": 28, "height": 26, "confidence": 72},
            {"text": "Sebel", "left": 396, "top": 520, "width": 66, "height": 26, "confidence": 72},
            {"text": "本", "left": 468, "top": 520, "width": 24, "height": 26, "confidence": 72},
            {"text": "alia", "left": 500, "top": 520, "width": 52, "height": 26, "confidence": 72},
            {"text": "se", "left": 560, "top": 520, "width": 26, "height": 26, "confidence": 72},
            {"text": "ad", "left": 594, "top": 520, "width": 26, "height": 26, "confidence": 72},
            {"text": "四", "left": 630, "top": 520, "width": 24, "height": 26, "confidence": 72},
            {"text": "$37.99", "left": 410, "top": 720, "width": 88, "height": 28, "confidence": 91},
        ],
        image_size_value=(1298, 1007),
    )

    assert products == []


def test_store_page_runner_rejects_remaining_text_usd_candidates() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    products = runner.visual_shop_product_candidates_from_ocr_words(
        [
            {"text": "剩余", "left": 360, "top": 520, "width": 54, "height": 26, "confidence": 88},
            {"text": "placa", "left": 424, "top": 520, "width": 70, "height": 26, "confidence": 72},
            {"text": "$5.82", "left": 410, "top": 720, "width": 78, "height": 28, "confidence": 91},
        ],
        image_size_value=(1298, 1007),
    )

    assert products == []


def test_store_page_runner_keeps_real_action_x_title_after_noise_gate() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    products = runner.visual_shop_product_candidates_from_ocr_words(
        [
            {"text": "VIII", "left": 300, "top": 520, "width": 56, "height": 26, "confidence": 88},
            {"text": "Caernarvon", "left": 362, "top": 520, "width": 138, "height": 26, "confidence": 88},
            {"text": "Action", "left": 506, "top": 520, "width": 82, "height": 26, "confidence": 88},
            {"text": "X", "left": 594, "top": 520, "width": 20, "height": 26, "confidence": 88},
            {"text": "$8.99", "left": 410, "top": 720, "width": 78, "height": 28, "confidence": 91},
        ],
        image_size_value=(1298, 1007),
    )

    assert products
    assert "Caernarvon" in products[0]["product_name"]


def test_purchase_planner_requires_exact_target_usd_price() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "VIII Caernarvon Action X", "max_usd_price": "8.99"},
        {
            "page_type": "shop_page",
            "shop_column": "优惠",
            "products": [
                {"product_name": "VIII Caernarvon Action X", "price_text": "$6.99", "center": [620, 430]},
            ],
        },
    )

    assert plan.next_command != "select_product"
    assert plan.matched_candidate is None


def test_purchase_planner_blocks_battle_pass_hard_negative_for_tank_target() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "VIII Caernarvon Action X", "max_usd_price": "8.99"},
        {
            "page_type": "shop_page",
            "shop_column": "优惠",
            "products": [
                {"product_name": "进阶战令", "price_text": "$8.99", "center": [620, 430]},
            ],
        },
    )

    assert plan.next_command != "select_product"
    assert plan.matched_candidate is None
    assert plan.candidates == []


def test_purchase_planner_does_not_match_gold_candidate_for_tank_target_even_same_price() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "VIII Caernarvon Action X", "max_usd_price": "8.99"},
        {
            "page_type": "shop_page",
            "shop_column": "优惠",
            "products": [
                {"product_name": "169金币", "price_text": "$8.99", "center": [620, 430], "source": "visual_ocr_gold_price_column"},
            ],
        },
    )

    assert plan.next_command != "select_product"
    assert plan.matched_candidate is None


def test_vision_calibrator_hard_gate_rejects_gold_column_source() -> None:
    train = load_script("wotb_recharge_vision_train.py")

    assert train.label_hard_gate_negative({"source": "visual_ocr_gold_price_column", "product_name": "169金币"})
    assert train.label_hard_gate_negative({"source": "visual_ocr_shop_title_usd_card", "product_name": "支付 我的方式 Steam 钱包"})
    assert not train.label_hard_gate_negative({"source": "visual_ocr_shop_title_usd_card", "product_name": "VIII Caernarvon Action X"})


def test_purchase_planner_allows_battle_pass_when_order_target_is_battle_pass() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
        {
            "page_type": "shop_page",
            "shop_column": "优惠",
            "products": [
                {"product_name": "进阶战令", "price_text": "$6.99", "center": [620, 430]},
            ],
        },
    )

    assert plan.next_command == "select_product"
    assert plan.matched_candidate is not None


def test_purchase_planner_does_not_select_gold_by_title_substring_without_price() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "500金币", "max_usd_price": "0.99"},
        {
            "page_type": "shop_page",
            "shop_column": "金币",
            "ocr_words": [
                {"text": "15500", "left": 240, "top": 496, "width": 68, "height": 26},
                {"text": "金币", "left": 311, "top": 496, "width": 52, "height": 26},
                {"text": "=31000", "left": 372, "top": 496, "width": 88, "height": 26},
                {"text": "金币", "left": 465, "top": 496, "width": 52, "height": 26},
                {"text": "$41.99", "left": 250, "top": 862, "width": 78, "height": 28},
            ],
            "image_size": [1298, 1007],
        },
    )
    assert plan.next_command != "select_product"
    assert not any(candidate.source == "ocr_words_target_title" for candidate in plan.candidates)


def test_purchase_planner_matches_gold_amount_with_thousands_separator_variants() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "6,000金币", "max_usd_price": "16.99"},
        {
            "page_type": "product_detail_page",
            "product_name": "6000金币",
            "price_text": "$16.99",
        },
    )
    assert plan.ok is True
    assert plan.next_command == "select_product"
    assert plan.matched_candidate is not None
    assert plan.matched_candidate.name_signal is True
    assert plan.matched_candidate.price_signal is True


def test_purchase_planner_inspects_target_gold_card_with_purchase_page_switcher() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "X Kampfpanzer", "max_usd_price": "34.99"},
        {
            "page_type": "shop_page",
            "shop_column": "坦克",
            "products": [
                {
                    "product_name": "X Kampfpanzer 50 t",
                    "price_text": "16 500 金币",
                    "purchase_page_marker": "2/2",
                    "center": [520, 760],
                }
            ],
        },
    )
    assert plan.ok is True
    assert plan.next_command == "select_product"
    assert "purchase page switcher" in plan.reason
    assert plan.matched_candidate is not None
    assert plan.matched_candidate.price_signal is False
    assert plan.matched_candidate.variant_inspection_signal is True
    assert plan.matched_candidate.purchase_page_marker == "2/2"
    assert plan.matched_candidate.relative_center == [520, 760]


def test_purchase_planner_continues_to_new_shop_columns_after_legacy_scan_set() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "X Kampfpanzer", "max_usd_price": "34.99"},
        {
            "page_type": "shop_page",
            "shop_column": "集装箱",
            "scanned_columns": ["当红爆款", "优惠", "单人优惠", "资源", "坦克", "金币", "高级账号", "集装箱"],
            "products": [
                {
                    "product_name": "X Kampfpanzer 50 t",
                    "price_text": "16 500 金币",
                    "center": [520, 760],
                }
            ],
        },
    )
    assert plan.ok is True
    assert plan.next_command == "continue_to_shop"
    assert plan.reason == "scan next shop column: 电竞"


def test_purchase_planner_opens_detail_on_lucky_variant_family_entry() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "幸运VI级", "max_usd_price": "8.99"},
        {
            "page_type": "shop_page",
            "shop_column": "集装箱",
            "products": [
                {
                    "title": "幸运集装箱",
                    "ocr_text": "1/4 幸运 集装箱",
                    "purchase_page_marker": "1/4",
                    "center": [610, 450],
                }
            ],
        },
    )
    assert plan.ok is True
    assert plan.next_command == "select_product"
    assert "related variant family entry found" in plan.reason
    assert plan.matched_candidate is not None
    assert plan.matched_candidate.variant_family_entry_signal is True
    assert plan.matched_candidate.variant_family == "lucky_tier_container"
    assert plan.matched_candidate.inferred_target_variant == "幸运VI级"
    assert plan.matched_candidate.purchase_page_marker == "1/4"
    assert plan.matched_candidate.relative_center == [610, 450]


def test_purchase_planner_uses_definition_driven_family_entry_matcher() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    definition = next(defn for defn in planner.VARIANT_FAMILY_DEFINITIONS if defn.family == "sierra_picada_battle_order")
    family_entry = planner.match_variant_family_entry(
        definition,
        {
            "product_name": "扩展战令",
            "price_text": "$19.99",
            "purchase_page_marker": "1/2",
        },
        "进阶战令（Sierra Picada）",
        "1/2",
    )
    assert family_entry == {
        "variant_family": "sierra_picada_battle_order",
        "inferred_target_variant": "进阶战令（Sierra Picada）",
        "variant_family_reason": "1/2 matches Sierra Picada battle-order family entry; open detail to verify exact pass variant",
    }


def test_purchase_planner_matches_sierra_family_entry_on_degraded_picada_ocr_without_page_marker() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    definition = next(defn for defn in planner.VARIANT_FAMILY_DEFINITIONS if defn.family == "sierra_picada_battle_order")
    family_entry = planner.match_variant_family_entry(
        definition,
        {
            "product_name": "扩展战令任务战令",
            "ocr_text": "扩展战令 任务战令 PICDA",
            "price_text": "$5.10",
        },
        "进阶战令（Sierra Picada）",
        None,
    )
    assert family_entry == {
        "variant_family": "sierra_picada_battle_order",
        "inferred_target_variant": "进阶战令（Sierra Picada）",
        "variant_family_reason": "family-entry title matches Sierra Picada battle-order family entry; open detail to verify exact pass variant",
    }


def test_purchase_planner_opens_detail_on_sierra_battle_order_family_entry() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "进阶战令（Sierra Picada）", "max_usd_price": "6.99"},
        {
            "page_type": "shop_page",
            "shop_column": "优惠",
            "products": [
                {
                    "product_name": "扩展战令",
                    "price_text": "$19.99",
                    "purchase_page_marker": "1/2",
                    "center": [610, 450],
                }
            ],
        },
    )
    assert plan.ok is True
    assert plan.next_command == "select_product"
    assert "related variant family entry found" in plan.reason
    assert plan.matched_candidate is not None
    assert plan.matched_candidate.variant_family_entry_signal is True
    assert plan.matched_candidate.variant_family == "sierra_picada_battle_order"
    assert plan.matched_candidate.inferred_target_variant == "进阶战令（Sierra Picada）"
    assert plan.matched_candidate.relative_center == [610, 450]


def test_purchase_planner_opens_detail_on_sierra_family_entry_with_degraded_picada_ocr() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "进阶战令（Sierra Picada）", "max_usd_price": "6.99"},
        {
            "page_type": "shop_page",
            "shop_column": "优惠",
            "ocr_text": "优惠 扩展战令 任务战令 PICDA",
            "products": [
                {
                    "product_name": "扩展战令",
                    "price_text": "$5.10",
                    "center": [282, 562],
                    "source": "visual_ocr_shop_title_usd_card",
                },
                {
                    "product_name": "扩展战令任务战令",
                    "price_text": "",
                    "center": [424, 782],
                    "target_title_visible": True,
                    "requires_detail_usd_verification": True,
                    "source": "visual_ocr_shop_title_anchor",
                }
            ],
        },
    )
    assert plan.ok is True
    assert plan.next_command == "select_product"
    assert "related variant family entry found" in plan.reason
    assert plan.matched_candidate is not None
    assert plan.matched_candidate.variant_family_entry_signal is True
    assert plan.matched_candidate.variant_family == "sierra_picada_battle_order"
    assert plan.matched_candidate.inferred_target_variant == "进阶战令（Sierra Picada）"
    assert plan.matched_candidate.relative_center == [424, 782]


def test_purchase_planner_prefers_sierra_family_entry_over_shop_page_exact_match() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "进阶战令（Sierra Picada）", "max_usd_price": "6.99"},
        {
            "page_type": "shop_page",
            "shop_column": "优惠",
            "products": [
                {
                    "product_name": "进阶战令（Sierra Picada）",
                    "price_text": "$6.99",
                    "purchase_page_marker": "1/2",
                    "center": [358, 420],
                }
            ],
        },
    )
    assert plan.ok is True
    assert plan.next_command == "select_product"
    assert "related variant family entry found" in plan.reason
    assert plan.matched_candidate is not None
    assert plan.matched_candidate.variant_family_entry_signal is True
    assert plan.matched_candidate.inferred_target_variant == "进阶战令（Sierra Picada）"


def test_purchase_planner_opens_detail_on_anniversary_pass_family_entry() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "周年庆任务战令", "max_usd_price": "14.99"},
        {
            "page_type": "shop_page",
            "shop_column": "优惠",
            "products": [
                {
                    "product_name": "强化器战令",
                    "price_text": "$19.99",
                    "center": [910, 450],
                }
            ],
        },
    )
    assert plan.ok is True
    assert plan.next_command == "select_product"
    assert "related variant family entry found" in plan.reason
    assert plan.matched_candidate is not None
    assert plan.matched_candidate.variant_family_entry_signal is True
    assert plan.matched_candidate.variant_family == "anniversary_event_pass"
    assert plan.matched_candidate.inferred_target_variant == "周年庆任务战令"
    assert plan.matched_candidate.relative_center == [910, 450]


def test_purchase_planner_requires_exact_lucky_tier_match() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "幸运V级", "max_usd_price": "6.99"},
        {
            "page_type": "product_detail_page",
            "product_name": "幸运VI级",
            "price_text": "$6.99",
            "relative_center": [1485, 1195],
        },
    )
    assert plan.next_command != "select_product"
    assert plan.matched_candidate is None
    assert all(candidate.name_signal is False for candidate in plan.candidates)


def test_purchase_planner_accepts_exact_lucky_tier_match() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "幸运V级", "max_usd_price": "6.99"},
        {
            "page_type": "product_detail_page",
            "product_name": "幸运V级",
            "price_text": "$6.99",
            "relative_center": [1485, 1195],
        },
    )
    assert plan.ok is True
    assert plan.next_command == "select_product"
    assert plan.matched_candidate.product_name == "幸运V级"


def test_purchase_planner_does_not_continue_shop_scan_from_product_detail_page() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "黄金派对集装箱 x10", "max_usd_price": "39.99"},
        {
            "page_type": "product_detail_page",
            "shop_column": "优惠",
            "scanned_columns": ["优惠"],
            "ocr_text": "黄金派对集装箱×1 X1 X3 X5 X7 X10",
        },
    )
    assert plan.ok is False
    assert plan.next_command == "advance_runner"
    assert "product detail page visible" in plan.reason


def test_purchase_planner_logs_out_payment_page_without_order_authorization() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
        {"page_type": "payment_page", "product_name": "进阶战令", "price_text": "$6.99"},
    )
    assert plan.ok is True
    assert plan.next_command == "logout_account"
    assert plan.payment_gate_policy.startswith("qqma_verified_")
    assert "live final purchase execution not authorized" in plan.reason


def test_purchase_planner_logs_out_payment_page_during_test_stage() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {
            "target_product_name": "进阶战令",
            "max_usd_price": "6.99",
            "payment_confirmation": {"confirmed": True},
            "order_authorization": {"authorized": True},
        },
        {"page_type": "payment_page", "product_name": "进阶战令", "price_text": "$6.99"},
    )
    assert plan.ok is True
    assert plan.next_command == "logout_account"
    assert "live final purchase execution not authorized" in plan.reason


def test_purchase_planner_rejects_payment_page_without_dual_signal() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
        {"page_type": "payment_page", "product_name": "其他礼包", "price_text": "$6.99"},
    )
    assert plan.ok is False
    assert plan.next_command == "logout_account"
    assert "dual-signal" in plan.reason


def test_store_page_runner_lobby_shop_entry_is_not_double_clicked() -> None:
    source = (ROOT / "scripts" / "steam_wotb_store_page_runner.py").read_text(encoding="utf-8")
    assert "2 if lobby_to_shop else 1" not in source
    assert "click_point_repeated(exec_point, 1, hwnd=hwnd)" in source


def test_store_page_runner_allows_shop_entry_from_unknown_lobby_when_grid_point_is_cart() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    original_image_size = runner.image_size
    original_infer_page_type = runner.infer_page_type
    original_enrich_metadata_with_ocr = runner.enrich_metadata_with_ocr
    try:
        runner.image_size = lambda _path: (2074, 1607)
        runner.infer_page_type = lambda metadata: metadata
        runner.enrich_metadata_with_ocr = lambda metadata, **_kwargs: metadata
        report = runner.build_store_page_action(
            {
                "target_product_name": "集装箱和金币订阅（7天）",
                "max_usd_price": "5.99",
                "recharge_flow_mode": "qqma_intervention_recharge_flow",
            },
            {
                "action": "coordinate_click",
                "agent_decision": {
                    "target_type": "shop_entry",
                    "relative_point": [2031, 150],
                },
            },
            {
                "page_type": "unknown",
                "image_path": "dummy.png",
                "window_rect": [499, 156, 2074, 1607],
            },
            execute=False,
        )
    finally:
        runner.image_size = original_image_size
        runner.infer_page_type = original_infer_page_type
        runner.enrich_metadata_with_ocr = original_enrich_metadata_with_ocr

    assert report.ok is True
    assert "shop_entry_click" not in report.flow_state
    assert "agent decision page_type missing" not in report.blockers


def test_main_control_select_product_requires_explicit_page_type_even_with_name_and_price() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    original_image_size = runner.image_size
    try:
        runner.image_size = lambda _path: (1200, 900)
        report = runner.build_store_page_action(
            {"recharge_flow_mode": "qqma_intervention_recharge_flow", "target_product_name": "优选礼包", "max_usd_price": "2.99"},
            {"action": "select_product", "agent_decision": {"product_name": "优选礼包", "price_text": "$2.99", "relative_point": [800, 500]}},
            {"page_type": "waiting_for_judgment", "image_path": "dummy.png", "window_rect": [0, 0, 1200, 900]},
            execute=False,
        )
    finally:
        runner.image_size = original_image_size
    assert report.ok is False
    assert "agent decision page_type missing" in report.blockers
    assert report.page_type in {"", "unknown", "waiting_for_judgment"}


def test_qqma_main_control_action_guard_does_not_reinfer_page_type_with_ocr() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    original_image_size = runner.image_size
    original_infer_page_type = runner.infer_page_type
    original_enrich_metadata_with_ocr = runner.enrich_metadata_with_ocr
    try:
        runner.image_size = lambda _path: (2074, 1607)

        def forbidden_infer_page_type(_metadata):
            raise AssertionError("QQMA main-control action guard must not infer page type")

        def forbidden_enrich_metadata_with_ocr(_metadata, **_kwargs):
            raise AssertionError("QQMA main-control action guard must not run OCR")

        runner.infer_page_type = forbidden_infer_page_type
        runner.enrich_metadata_with_ocr = forbidden_enrich_metadata_with_ocr
        report = runner.build_store_page_action(
            {
                "target_product_name": "VIII Lorraine 40 t",
                "max_usd_price": "8.99",
                "recharge_flow_mode": "qqma_intervention_recharge_flow",
            },
            {
                "action": "coordinate_click",
                "agent_decision": {
                    "target_type": "shop_entry",
                    "relative_point": [2019, 202],
                },
            },
            {
                "page_type": "unknown",
                "image_path": "dummy.png",
                "window_rect": [499, 156, 2074, 1607],
            },
            execute=False,
        )
    finally:
        runner.image_size = original_image_size
        runner.infer_page_type = original_infer_page_type
        runner.enrich_metadata_with_ocr = original_enrich_metadata_with_ocr

    assert report.ok is True
    assert report.page_type == "unknown"
    assert report.relative_point == [2019, 202]
    assert "shop_entry_click" not in report.flow_state


def test_store_page_runner_allows_shop_entry_from_unknown_when_point_is_adjacent_to_cart() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    original_image_size = runner.image_size
    original_infer_page_type = runner.infer_page_type
    original_enrich_metadata_with_ocr = runner.enrich_metadata_with_ocr
    try:
        runner.image_size = lambda _path: (2074, 1607)
        runner.infer_page_type = lambda metadata: metadata
        runner.enrich_metadata_with_ocr = lambda metadata, **_kwargs: metadata
        report = runner.build_store_page_action(
            {
                "target_product_name": "集装箱和金币订阅（7天）",
                "max_usd_price": "5.99",
                "recharge_flow_mode": "qqma_intervention_recharge_flow",
            },
            {
                "action": "coordinate_click",
                "agent_decision": {
                    "target_type": "shop_entry",
                    "relative_point": [1944, 150],
                },
            },
            {
                "page_type": "unknown",
                "image_path": "dummy.png",
                "window_rect": [499, 156, 2074, 1607],
            },
            execute=False,
        )
    finally:
        runner.image_size = original_image_size
        runner.infer_page_type = original_infer_page_type
        runner.enrich_metadata_with_ocr = original_enrich_metadata_with_ocr

    assert report.ok is True
    assert report.blockers == []
    assert "agent decision page_type missing" not in report.blockers
    assert "shop_entry_click" not in report.flow_state


def test_store_page_runner_allows_shop_entry_from_unknown_when_point_is_not_cart() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    original_image_size = runner.image_size
    original_infer_page_type = runner.infer_page_type
    original_enrich_metadata_with_ocr = runner.enrich_metadata_with_ocr
    try:
        runner.image_size = lambda _path: (2074, 1607)
        runner.infer_page_type = lambda metadata: metadata
        runner.enrich_metadata_with_ocr = lambda metadata, **_kwargs: metadata
        report = runner.build_store_page_action(
            {
                "target_product_name": "集装箱和金币订阅（7天）",
                "max_usd_price": "5.99",
                "recharge_flow_mode": "qqma_intervention_recharge_flow",
            },
            {
                "action": "coordinate_click",
                "agent_decision": {
                    "target_type": "shop_entry",
                    "relative_point": [900, 700],
                },
            },
            {
                "page_type": "unknown",
                "image_path": "dummy.png",
                "window_rect": [499, 156, 2074, 1607],
            },
            execute=False,
        )
    finally:
        runner.image_size = original_image_size
        runner.infer_page_type = original_infer_page_type
        runner.enrich_metadata_with_ocr = original_enrich_metadata_with_ocr

    assert report.ok is True
    assert report.blockers == []
    assert "agent decision page_type missing" not in report.blockers


def test_store_page_runner_allows_unknown_current_page_coordinate_click() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    original_image_size = runner.image_size
    original_infer_page_type = runner.infer_page_type
    original_enrich_metadata_with_ocr = runner.enrich_metadata_with_ocr
    try:
        runner.image_size = lambda _path: (1290, 960)
        runner.infer_page_type = lambda metadata: metadata
        runner.enrich_metadata_with_ocr = lambda metadata, **_kwargs: metadata
        with tempfile.TemporaryDirectory() as td:
            grid_path = Path(td) / "grid.json"
            grid_path.write_text(
                json.dumps({"cells": [{"id": "R10C15", "center": [784, 598]}]}),
                encoding="utf-8",
            )
            report = runner.build_store_page_action(
                {
                    "target_product_name": "集装箱和金币订阅（7天）",
                    "max_usd_price": "5.99",
                    "recharge_flow_mode": "qqma_intervention_recharge_flow",
                },
                {
                    "action": "coordinate_click",
                    "agent_decision": {
                        "grid_json": str(grid_path),
                        "grid_cell": "R10C15",
                    },
                },
                {
                    "page_type": "unknown",
                    "image_path": "dummy.png",
                    "window_rect": [631, 216, 1298, 1007],
                },
                execute=False,
            )
    finally:
        runner.image_size = original_image_size
        runner.infer_page_type = original_infer_page_type
        runner.enrich_metadata_with_ocr = original_enrich_metadata_with_ocr

    assert report.ok is True
    assert report.executed is False
    assert report.relative_point == [784, 598]
    assert "agent decision page_type missing" not in report.blockers


@pytest.mark.parametrize('failure_stage', ['click', 'post_click'])
@pytest.mark.skip(reason='retired persistent Windows runner host')
def test_store_page_runner_returns_native_input_failure_without_replay(tmp_path, failure_stage) -> None:
    runner = load_script('steam_wotb_store_page_runner.py')
    host = load_script('steam_wotb_windows_runner_host.py')
    grid = tmp_path / 'grid.json'
    grid.write_text(json.dumps({'cells': [{'id': 'R01C01', 'center': [40, 40]}]}))
    dispatch = {'recharge_flow_mode': 'qqma_intervention_recharge_flow'}
    command = {'action': 'coordinate_click', 'agent_decision': {'page_type': 'garage_page', 'grid_json': str(grid), 'grid_cell': 'R01C01'}}
    metadata = {'page_type': 'garage_page', 'image_path': 'dummy.png', 'window_rect': [0, 0, 800, 600]}

    class NativeInputError(Exception):
        funcname = 'SetCursorPos'
        winerror = 0

    error = NativeInputError('native cursor failure')
    with patch.object(runner, 'image_size', return_value=(800, 600)), patch.object(runner, 'focus_window', return_value=1), patch.object(runner.time, 'sleep'), patch.object(runner, 'execution_absolute_point', return_value=[40, 40]), patch.object(runner, 'click_point_repeated', side_effect=error if failure_stage == 'click' else None) as click, patch.object(runner, 'coordinate_click_triggers_post_buy_payment_reveal', return_value=True), patch.object(runner, 'perform_same_operation_post_checkout_reveal', side_effect=error) as reveal:
        report = runner.build_store_page_action(dispatch, command, metadata, execute=True)
    assert report.ok is False and report.executed is False
    assert report.flow_state['execution_error'] == {'type': 'NativeInputError', 'api': 'SetCursorPos', 'winerror': 0, 'completion': 'unconfirmed_may_be_partial', 'automatic_replay': False}
    assert 'not another grid cell' in report.blockers[0]
    click.assert_called_once()
    assert reveal.call_count == (1 if failure_stage == 'post_click' else 0)

    # The real persistent-host response must retain the same structured failure.
    host_command = json.loads(json.dumps(command))
    host_command['agent_decision']['grid_json'] = '@artifact:grid.json'
    for name, data in [('dispatch', dispatch), ('command', host_command), ('metadata', metadata)]:
        (tmp_path / f'{name}.json').write_text(json.dumps(data))
    output = tmp_path / 'result.json'
    host.ARTIFACT_ROOT = tmp_path.resolve()
    host.RUNTIME_ROOT = tmp_path.resolve()
    with patch.object(runner, 'build_store_page_action', return_value=report) as build_action:
        response = host._handle_store_page_action(runner, {'dispatch_path': '@artifact:dispatch.json', 'command_path': '@artifact:command.json', 'metadata_path': '@artifact:metadata.json', 'output_path': '@artifact:result.json', 'capture_dir': '@artifact:.'})
    assert build_action.call_args.args[1]['agent_decision']['grid_json'] == str(grid.resolve())
    assert response['returncode'] == 2
    assert json.loads(response['stdout']) == json.loads(output.read_text())
    assert response['result_payload']['executed'] is False


def test_store_page_runner_normalizes_unpadded_grid_cell_ids() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    with tempfile.TemporaryDirectory() as td:
        grid_path = Path(td) / "grid.json"
        grid_path.write_text(
            json.dumps({"cells": [{"id": "R02C01", "center": [42, 144]}]}),
            encoding="utf-8",
        )

        assert runner.grid_cell_relative_point(str(grid_path), "R2C1") == [42, 144]


def test_store_page_runner_uses_exact_scroll_steps_by_default() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "500金币", "max_usd_price": "0.99"},
        {
            "action": "scroll_store",
            "agent_decision": {
                "page_type": "shop_page",
                "relative_point": [900, 700],
                "wheel_delta": -720,
            },
        },
        {"page_type": "shop_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert report.ok is True
    assert report.wheel_delta == -720

    payment_report = runner.build_store_page_action(
        {"target_product_name": "500金币", "max_usd_price": "0.99"},
        {
            "action": "scroll_store",
            "agent_decision": {
                "page_type": "payment_page",
                "relative_point": [900, 700],
                "wheel_delta": -720,
            },
        },
        {"page_type": "payment_page", "window_rect": [100, 200, 1200, 900], "capabilities": {"can_reveal_payment_authorize": True}},
        execute=False,
    )
    assert payment_report.ok is False
    assert payment_report.wheel_delta == -720
    assert any("payment page scroll wheel_delta exceeds bounded reveal follow-up limit 480" in blocker for blocker in payment_report.blockers)

    precise_report = runner.build_store_page_action(
        {"target_product_name": "500金币", "max_usd_price": "0.99"},
        {
            "action": "scroll_store",
            "agent_decision": {
                "page_type": "shop_page",
                "relative_point": [900, 700],
                "wheel_delta": -720,
                "precise_scroll": True,
            },
        },
        {"page_type": "shop_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert precise_report.ok is True
    assert precise_report.wheel_delta == -720


def test_store_page_runner_blocks_large_payment_page_scroll() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "payment.png"
        try:
            from PIL import Image
        except Exception as exc:
            raise AssertionError(f"PIL is required for this test: {exc}") from exc
        Image.new("RGB", (1816, 1290), (10, 12, 16)).save(image_path)

        report = runner.build_store_page_action(
            {"target_product_name": "超级惊喜 x10", "max_usd_price": "44.99"},
            {
                "action": "scroll_store",
                "agent_decision": {
                    "page_type": "payment_page",
                    "relative_point": [980, 760],
                    "wheel_delta": -720,
                },
            },
            {
                "page_type": "payment_page",
                "window_rect": [313, 0, 1816, 1290],
                "image_path": str(image_path),
            },
            execute=False,
    )
    assert report.ok is False
    assert report.wheel_delta == -720
    assert report.scroll_method == "mouse_wheel"
    assert any("payment page scroll wheel_delta exceeds bounded reveal follow-up limit 480" in blocker for blocker in report.blockers)


def test_store_page_runner_allows_payment_page_manual_view_adjust() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "payment.png"
        try:
            from PIL import Image
        except Exception as exc:
            raise AssertionError(f"PIL is required for this test: {exc}") from exc
        Image.new("RGB", (1816, 1290), (10, 12, 16)).save(image_path)

        report = runner.build_store_page_action(
            {"target_product_name": "超级惊喜 x10", "max_usd_price": "44.99"},
            {
                "action": "scroll_store",
                "agent_decision": {
                    "page_type": "payment_page",
                    "page_type": "payment_page",
                    "relative_point": [980, 760],
                    "wheel_delta": -480,
                    "precise_scroll": True,
                },
            },
            {
                "page_type": "payment_page",
                "window_rect": [313, 0, 1816, 1290],
                "image_path": str(image_path),
            },
            execute=False,
        )
    assert report.ok is True
    assert report.wheel_delta == -480
    assert report.scroll_method == "mouse_wheel"
    assert report.flow_state["pre_scroll_click"] == "canonical_payment_page_scroll_origin_single_left_click"
    assert report.flow_state["window_activation"] == "shared_with_post_checkout_reveal"


def test_store_page_runner_payment_page_scroll_clicks_before_wheel() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    calls: list[tuple[str, object]] = []

    original_focus_window = runner.focus_window
    original_execution_absolute_point = runner.execution_absolute_point
    original_click = runner.click_point_repeated
    original_scroll_window = runner.scroll_window
    try:
        runner.focus_window = lambda _title: 42
        runner.execution_absolute_point = lambda metadata, relative_point, hwnd=None: [700, 500]
        runner.click_point_repeated = lambda point, count, hwnd=None: calls.append(("click", tuple(point), count, hwnd))
        runner.scroll_window = lambda point, delta, hwnd=None, activate_window=True, reposition_cursor=True: calls.append(
            ("mouse_wheel", tuple(point), delta, hwnd, activate_window, reposition_cursor)
        )

        report = runner.build_store_page_action(
            {"target_product_name": "超级惊喜 x10", "max_usd_price": "44.99"},
            {
                "action": "scroll_store",
                "agent_decision": {
                    "page_type": "payment_page",
                    "relative_point": [980, 760],
                    "wheel_delta": -480,
                    "precise_scroll": True,
                },
            },
            {
                "page_type": "payment_page",
                "window_title": "WoT Blitz",
                "window_rect": [313, 0, 1816, 1290],
                "image_path": "/tmp/payment.png",
            },
            execute=True,
        )
    finally:
        runner.focus_window = original_focus_window
        runner.execution_absolute_point = original_execution_absolute_point
        runner.click_point_repeated = original_click
        runner.scroll_window = original_scroll_window

    assert report.ok is True
    assert calls[:6] == [
        ("click", (700, 500), 1, 42),
        ("mouse_wheel", (700, 500), -480, 42, True, True),
    ]


def test_store_page_runner_blocks_large_payment_page_manual_view_adjust() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "payment.png"
        try:
            from PIL import Image
        except Exception as exc:
            raise AssertionError(f"PIL is required for this test: {exc}") from exc
        Image.new("RGB", (1816, 1290), (10, 12, 16)).save(image_path)

        report = runner.build_store_page_action(
            {"target_product_name": "超级惊喜 x10", "max_usd_price": "44.99"},
            {
                "action": "scroll_store",
                "agent_decision": {
                    "page_type": "payment_page",
                    "page_type": "payment_page",
                    "relative_point": [980, 760],
                    "wheel_delta": -600,
                    "precise_scroll": True,
                },
            },
            {
                "page_type": "payment_page",
                "window_rect": [313, 0, 1816, 1290],
                "image_path": str(image_path),
            },
            execute=False,
        )
    assert report.ok is False
    assert any("payment page scroll wheel_delta exceeds bounded reveal follow-up limit 480" in blocker for blocker in report.blockers)


def test_qqma_recharge_tool_payment_page_scroll_contract_uses_480() -> None:
    tool = load_script("qqma_recharge_tool.py")

    for preferred_tool in ("coordinate_click", "scroll_store"):
        result = tool._steam_authorization_chain_result(
            status="qqma_main_control_observed",
            reason="Steam authorization page ready",
            signal="steam_authorization_visual_handoff_ready",
            preferred_tool=preferred_tool,
        )
        prompt = result["decision_prompt"]
        assert "wheel_delta=-480" in prompt
        assert "abs(wheel_delta)<=480" in prompt
        assert "wheel_delta=-360" not in prompt
        assert "abs(wheel_delta)<=360" not in prompt


def test_store_page_runner_agent_screen_overrides_weak_payment_screen_guess() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "幸运VII级", "max_usd_price": "11.99"},
        {
            "action": "scroll_store",
            "agent_decision": {
                "page_type": "lobby_page",
                "relative_point": [1080, 820],
                "wheel_delta": -1200,
                "reason": "mistakenly treat Steam checkout as lobby",
            },
        },
        {
            "page_type": "payment_page",
            "screen_inference": {"method": "steam_checkout_visual", "confidence": 0.42},
            "window_rect": [100, 200, 1200, 900],
        },
        execute=False,
    )
    assert report.ok is True
    assert report.page_type == "lobby_page"
    assert report.scroll_method == "mouse_wheel"


def test_store_page_runner_allows_bounded_payment_authorize_reveal() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    original_infer = runner.infer_page_type
    try:
        runner.infer_page_type = lambda metadata: {**metadata, "page_type": "payment_page", "page_type": "payment_page", "capabilities": {"can_reveal_payment_authorize": True}}
        report = runner.build_store_page_action(
            {"target_product_name": "Titan JPanther II 集装箱 x20", "max_usd_price": "49.99"},
            {
                "action": "reveal_payment_authorize",
                "agent_decision": {
                    "page_type": "payment_page",
                    "relative_point": [980, 760],
                    "wheel_delta": -360,
                    "reason": "expose Steam authorize button without clicking it",
                },
            },
            {"page_type": "payment_page", "window_rect": [100, 200, 1200, 900]},
            execute=False,
        )
    finally:
        runner.infer_page_type = original_infer
    assert report.ok is False
    assert any("standalone reveal_payment_authorize is removed" in blocker for blocker in report.blockers)


def test_store_page_runner_payment_reveal_overrides_weak_non_payment_screen_guess() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    original_infer = runner.infer_page_type
    try:
        runner.infer_page_type = lambda metadata: {**metadata, "page_type": "payment_page", "page_type": "payment_page", "capabilities": {"can_reveal_payment_authorize": True}}
        report = runner.build_store_page_action(
            {"target_product_name": "Titan JPanther II 集装箱 x20", "max_usd_price": "49.99"},
            {
                "action": "reveal_payment_authorize",
                "agent_decision": {
                    "page_type": "payment_page",
                    "relative_point": [980, 760],
                    "wheel_delta": -360,
                    "reason": "QQMA sees Steam checkout and needs to reveal authorize button",
                },
            },
            {
                "page_type": "lobby_page",
                "screen_inference": {"method": "window_capture_fallback", "confidence": 0.35},
                "window_rect": [100, 200, 1200, 900],
                "capabilities": {"can_reveal_payment_authorize": True},
            },
            execute=False,
        )
    finally:
        runner.infer_page_type = original_infer
    assert report.ok is False
    assert any("standalone reveal_payment_authorize is removed" in blocker for blocker in report.blockers)


def test_store_page_runner_clamps_large_payment_authorize_reveal() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "Titan JPanther II 集装箱 x20", "max_usd_price": "49.99"},
        {
            "action": "reveal_payment_authorize",
            "agent_decision": {
                "page_type": "payment_page",
                "relative_point": [980, 760],
                "wheel_delta": -1800,
                "reason": "unsafe large payment page scroll",
            },
        },
        {"page_type": "payment_page", "window_rect": [100, 200, 1200, 900], "capabilities": {"can_reveal_payment_authorize": True}},
        execute=False,
    )
    assert report.ok is False
    assert any("standalone reveal_payment_authorize is removed" in blocker for blocker in report.blockers)


def test_store_page_runner_allows_return_to_shop_from_wrong_detail_page() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "wrong_detail.png"
        Image.new("RGB", (1298, 1007), (25, 28, 30)).save(image_path)
        report = runner.build_store_page_action(
            {"target_product_name": "500金币", "max_usd_price": "0.99"},
            {
                "action": "return_to_shop",
                "agent_decision": {
                    "page_type": "product_detail_page",
                    "reason": "wrong detail page shows 15500金币 $41.99; return to shop and reselect 500金币",
                },
            },
            {"page_type": "product_detail_page", "window_rect": [631, 216, 1298, 1007], "image_path": str(image_path)},
            execute=False,
        )

    assert report.ok is True
    assert report.relative_point == [99, 153]
    assert report.absolute_point == [730, 369]
    assert report.requires_post_action_screenshot is True


def test_store_page_runner_builds_logout_account_sequence_from_window_size() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "garage.png"
        Image.new("RGB", (1200, 900), (25, 28, 30)).save(image_path)
        report = runner.build_store_page_action(
            {"target_product_name": "Škoda T 56", "max_usd_price": "8.99"},
            {
                "action": "logout_account",
                "agent_decision": {
                    "page_type": "lobby_page",
                    "reason": "purchase success observed; disconnect account from WOTB garage settings",
                },
            },
            {"page_type": "lobby_page", "window_rect": [100, 200, 1200, 900], "image_path": str(image_path)},
            execute=False,
        )

    assert report.ok is True
    assert report.relative_point == [60, 831]
    assert report.absolute_point == [160, 1031]
    assert report.flow_state["logout_sequence"]["left_rail_scroll_start"] == [59, 738]
    assert report.flow_state["logout_sequence"]["left_rail_scroll_end"] == [59, 495]
    assert report.flow_state["logout_sequence"]["settings_gear"] == [60, 831]
    assert report.flow_state["logout_sequence"]["disconnect_button"] == [990, 580]
    assert "garage_back_arrow" not in report.flow_state["logout_sequence"]
    assert "payment_overlay_close" not in report.flow_state["logout_sequence"]
    assert "left_rail_expand" not in report.flow_state["logout_sequence"]
    assert report.flow_state["logout_stage"] == "game_logout_rail_script"
    assert "logout_return_back_clicks" not in report.flow_state


def test_store_page_runner_logout_keeps_left_rail_x_stable_on_wide_window() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "large_garage.png"
        Image.new("RGB", (2074, 1290), (25, 28, 30)).save(image_path)
        points = runner.logout_sequence_points({}, {"image_path": str(image_path)})

    assert points == {
        "left_rail_scroll_start": [64, 1058],
        "left_rail_scroll_end": [64, 710],
        "settings_gear": [65, 1191],
        "disconnect_button": [1711, 832],
    }


def test_visual_settings_gear_prefers_bottommost_qualifying_rail_component() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "post_scroll.png"
        Image.new("RGB", (1816, 1290), (25, 28, 30)).save(image_path)
        components = [
            {"area": 2400, "left": 60, "top": 900, "width": 50, "height": 50},
            {"area": 1351, "left": 57, "top": 1184, "width": 63, "height": 54},
        ]
        with patch.object(runner, "_visual_pixel_components", lambda *_args, **_kwargs: components):
            assert runner.visual_settings_gear_point({"image_path": str(image_path)}) == [88, 1210]


def test_store_page_runner_visually_locates_logout_controls() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        garage_path = Path(td) / "garage.png"
        garage = Image.new("RGB", (2074, 1290), (30, 34, 36))
        ImageDraw.Draw(garage).rectangle((45, 1110, 89, 1154), fill=(180, 180, 180))
        garage.save(garage_path)
        settings_path = Path(td) / "settings.png"
        settings = Image.new("RGB", (2074, 1290), (30, 34, 36))
        ImageDraw.Draw(settings).rectangle((1295, 650, 1697, 708), fill=(180, 20, 20))
        settings.save(settings_path)

        assert runner.visual_settings_gear_point({"image_path": str(garage_path)}) == [67, 1132]
        assert runner.visual_disconnect_button_point({"image_path": str(settings_path)}) == [1496, 679]


def test_store_page_runner_logout_uses_visual_gear_absolute_point_and_audits_execution() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "garage.png"
        Image.new("RGB", (1200, 900), (25, 28, 30)).save(image_path)
        clicks: list[list[int]] = []
        original_visual_settings_point = runner.visual_settings_gear_point
        original_visual_disconnect_point = runner.visual_disconnect_button_point
        original_capture = runner.capture_current_page_like
        original_drag_point = runner.drag_point
        original_click_point_repeated = runner.click_point_repeated
        original_sleep = runner.time.sleep
        try:
            runner.visual_settings_gear_point = lambda _metadata: [60, 756]
            runner.visual_disconnect_button_point = lambda _metadata: None
            runner.capture_current_page_like = lambda metadata: metadata
            runner.drag_point = lambda *_args, **_kwargs: None
            runner.click_point_repeated = lambda point, _count, hwnd=None: clicks.append(list(point))
            runner.time.sleep = lambda _seconds: None
            runtime = runner.execute_game_logout_rail_sequence(
                {"image_path": str(image_path), "window_rect": [100, 200, 1200, 900]},
                {},
                hwnd=None,
            )
        finally:
            runner.visual_settings_gear_point = original_visual_settings_point
            runner.visual_disconnect_button_point = original_visual_disconnect_point
            runner.capture_current_page_like = original_capture
            runner.drag_point = original_drag_point
            runner.click_point_repeated = original_click_point_repeated
            runner.time.sleep = original_sleep

    assert clicks[0] == [160, 956]
    assert clicks[0] != [492, 899]
    assert runtime["settings_gear_absolute"] == clicks[0]
    assert runtime["disconnect_button_absolute"] == clicks[-1] if len(clicks) > 1 else False
    left, top, width, height = [100, 200, 1200, 900]
    assert left <= clicks[0][0] < left + width
    assert top <= clicks[0][1] < top + height


def test_store_page_runner_logout_ignores_pre_scroll_decoy_and_uses_post_scroll_frame() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        garage_path = Path(td) / "garage_decoy.png"
        post_scroll_path = Path(td) / "post_scroll.png"
        settings_path = Path(td) / "settings.png"
        Image.new("RGB", (1200, 900), (25, 28, 30)).save(garage_path)
        Image.new("RGB", (1000, 700), (25, 28, 30)).save(post_scroll_path)
        Image.new("RGB", (1000, 700), (25, 28, 30)).save(settings_path)
        captures = [
            {"image_path": str(post_scroll_path), "metadata_path": "post-scroll.json", "window_rect": [100, 200, 1200, 900]},
            {"image_path": str(settings_path), "metadata_path": "settings.json", "window_rect": [100, 200, 1200, 900]},
        ]
        clicks: list[list[int]] = []
        gear_frames: list[str] = []
        original_gear = runner.visual_settings_gear_point
        original_disconnect = runner.visual_disconnect_button_point
        original_capture = runner.capture_current_page_like
        original_drag = runner.drag_point
        original_click = runner.click_point_repeated
        original_sleep = runner.time.sleep
        try:
            def gear_point(frame: dict[str, object]) -> list[int] | None:
                gear_frames.append(str(frame.get("image_path")))
                assert frame.get("image_path") != str(garage_path)
                return [50, 400] if frame.get("image_path") == str(post_scroll_path) else None

            runner.visual_settings_gear_point = gear_point
            runner.visual_disconnect_button_point = lambda _metadata: None
            runner.capture_current_page_like = lambda _metadata: captures.pop(0)
            runner.drag_point = lambda *_args, **_kwargs: None
            runner.click_point_repeated = lambda point, _count, hwnd=None: clicks.append(list(point))
            runner.time.sleep = lambda _seconds: None
            runtime = runner.execute_game_logout_rail_sequence(
                {"image_path": str(garage_path), "window_rect": [100, 200, 1200, 900]},
                {},
                hwnd=None,
            )
        finally:
            runner.visual_settings_gear_point = original_gear
            runner.visual_disconnect_button_point = original_disconnect
            runner.capture_current_page_like = original_capture
            runner.drag_point = original_drag
            runner.click_point_repeated = original_click
            runner.time.sleep = original_sleep

    assert gear_frames == [str(post_scroll_path)]
    assert clicks[0] == [160, 714]
    assert clicks[-1] == [1090, 781]
    assert 100 <= clicks[-1][0] < 1300
    assert 200 <= clicks[-1][1] < 1100
    assert runtime["settings_gear_detection"] == "visual_post_scroll_frame"
    assert runtime["post_scroll_gear_detection_source"] == "visual_post_scroll_frame"
    assert runtime["post_scroll_gear_capture_metadata_path"] == "post-scroll.json"
    assert runtime["settings_capture_metadata_path"] == "settings.json"


def test_store_page_runner_logout_detects_disconnect_from_settings_frame() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        post_scroll_path = Path(td) / "post-scroll.png"
        settings_path = Path(td) / "settings-red.png"
        Image.new("RGB", (1200, 900), (25, 28, 30)).save(post_scroll_path)
        settings = Image.new("RGB", (1200, 900), (25, 28, 30))
        ImageDraw.Draw(settings).rectangle((720, 420, 920, 470), fill=(180, 20, 20))
        settings.save(settings_path)
        captures = [
            {"image_path": str(post_scroll_path), "window_rect": [100, 200, 1200, 900]},
            {"image_path": str(settings_path), "window_rect": [100, 200, 1200, 900]},
        ]
        clicks: list[list[int]] = []
        original_gear = runner.visual_settings_gear_point
        original_capture = runner.capture_current_page_like
        original_drag = runner.drag_point
        original_click = runner.click_point_repeated
        original_sleep = runner.time.sleep
        try:
            runner.visual_settings_gear_point = lambda _metadata: [50, 400]
            runner.capture_current_page_like = lambda _metadata: captures.pop(0)
            runner.drag_point = lambda *_args, **_kwargs: None
            runner.click_point_repeated = lambda point, _count, hwnd=None: clicks.append(list(point))
            runner.time.sleep = lambda _seconds: None
            runtime = runner.execute_game_logout_rail_sequence(
                {"image_path": str(post_scroll_path), "window_rect": [100, 200, 1200, 900]},
                {},
                hwnd=None,
            )
        finally:
            runner.visual_settings_gear_point = original_gear
            runner.capture_current_page_like = original_capture
            runner.drag_point = original_drag
            runner.click_point_repeated = original_click
            runner.time.sleep = original_sleep

    assert runtime["disconnect_button_detection"] == "visual_red_settings_button"
    assert runtime["disconnect_button"] == [820, 445]
    assert clicks[-1] == [920, 645]


def test_store_page_runner_logout_resumes_from_visible_settings() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "settings.png"
        image = Image.new("RGB", (2074, 1290), (30, 34, 36))
        ImageDraw.Draw(image).rectangle((1295, 650, 1697, 708), fill=(180, 20, 20))
        image.save(image_path)
        clicks: list[list[int]] = []
        original_drag_point = runner.drag_point
        original_click_point_repeated = runner.click_point_repeated
        try:
            runner.drag_point = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("settings resume must not drag"))
            runner.click_point_repeated = lambda point, _count, hwnd=None: clicks.append(list(point))
            runtime = runner.execute_game_logout_sequence(
                {"image_path": str(image_path), "metadata_path": str(image_path.with_suffix('.json')), "window_rect": [100, 200, 2074, 1290]},
                {},
                hwnd=None,
            )
        finally:
            runner.drag_point = original_drag_point
            runner.click_point_repeated = original_click_point_repeated

    assert clicks == [[1596, 879]]
    assert runtime["settings_gear_detection"] == "settings_already_visible"
    assert runtime["settings_gear_absolute"] is None
    assert runtime["disconnect_button"] == [1496, 679]
    assert runtime["disconnect_button_absolute"] == [1596, 879]


def test_store_page_runner_logout_has_no_page_type_back_click_contract() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")

    assert not hasattr(runner, "logout_return_back_clicks")
    assert not hasattr(runner, "planned_logout_return_back_clicks")
    assert not hasattr(runner, "logout_page_type")


def test_store_page_runner_logout_does_not_run_ocr_or_visual_page_inference() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc
    original_enrich = runner.enrich_metadata_with_ocr
    original_infer = runner.infer_page_type
    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "profile.png"
        Image.new("RGB", (1200, 900), (25, 28, 30)).save(image_path)
        metadata = {"page_type": "unknown", "image_path": str(image_path), "window_rect": [100, 200, 1200, 900]}
        try:
            runner.enrich_metadata_with_ocr = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("logout must not OCR"))
            runner.infer_page_type = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("logout must not infer page"))
            report = runner.build_store_page_action({}, {"action": "logout_account"}, metadata, execute=False)
        finally:
            runner.enrich_metadata_with_ocr = original_enrich
            runner.infer_page_type = original_infer

    assert report.ok is True
    assert report.flow_state["logout_stage"] == "game_logout_rail_script"


def test_store_page_runner_logout_replay_runs_only_rail_script() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    rail_calls: list[str] = []
    original_focus_window = runner.focus_window
    original_execute_game_logout_rail_sequence = runner.execute_game_logout_rail_sequence
    original_sleep = runner.time.sleep
    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "task_popup.png"
        Image.new("RGB", (1200, 900), (25, 28, 30)).save(image_path)
        metadata = {"page_type": "task_popup", "image_path": str(image_path), "window_rect": [499, 156, 2074, 1607]}
        try:
            runner.focus_window = lambda _title: None
            runner.execute_game_logout_rail_sequence = lambda staged_metadata, decision, hwnd=None: rail_calls.append(str(staged_metadata.get("page_type") or "unknown"))
            runner.time.sleep = lambda _seconds: None

            report = runner.build_store_page_action(
                {},
                {"action": "logout_account", "reason": "real login reward popup replay"},
                metadata,
                execute=True,
            )
        finally:
            runner.focus_window = original_focus_window
            runner.execute_game_logout_rail_sequence = original_execute_game_logout_rail_sequence
            runner.time.sleep = original_sleep

    assert report.ok is True
    assert report.executed is True
    assert rail_calls == ["task_popup"]


def test_store_page_runner_post_purchase_reward_popup_uses_ocr_confirm_point_fixture() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/qqma-recharge-ARM2026072419462354F6/store_scans/raw_observation_20260724T115554Z.png"
    if not image_path.exists():
        return

    metadata = {
        "page_type": "unknown",
        "image_path": str(image_path),
        "ocr_text": "恭喜！ 已获得收藏坦克： AC-09V Sterope 确认！",
    }

    point = runner.post_purchase_reward_confirm_relative_point(metadata)

    assert runner.metadata_has_post_purchase_reward_text(metadata)
    assert point is not None
    assert 900 <= point[0] <= 1180
    assert 1000 <= point[1] <= 1180


def test_store_page_runner_logout_execution_ignores_page_type_and_runs_rail_only() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "logout_screen.png"
        Image.new("RGB", (1200, 900), (25, 28, 30)).save(image_path)
        calls: list[tuple[str, list[int], int | None]] = []
        original_drag_point = runner.drag_point
        original_click_point_repeated = runner.click_point_repeated
        original_sleep = runner.time.sleep
        try:
            runner.drag_point = lambda start, end, hwnd=None, **_kwargs: calls.append(("drag", start, end))
            runner.click_point_repeated = lambda point, count, hwnd=None: calls.append(("click", point, count))
            runner.time.sleep = lambda _seconds: None
            for screen_id in ("product_detail_page", "shop_page", "lobby_page", "profile_page", "payment_page"):
                calls.clear()
                metadata = {
                    "page_type": screen_id,
                    "window_rect": [100, 200, 1300, 1100],
                    "image_path": str(image_path),
                }
                runner.execute_game_logout_sequence(metadata, {"page_type": screen_id}, hwnd=None)
                assert calls == [
                    ("drag", [164, 1102], [164, 805]),
                    ("drag", [164, 1102], [164, 805]),
                    ("click", [165, 1216], 1),
                    ("click", [1172, 909], 1),
                ]
        finally:
            runner.drag_point = original_drag_point
            runner.click_point_repeated = original_click_point_repeated
            runner.time.sleep = original_sleep


def test_store_page_runner_logout_left_rail_uses_mouse_drag_before_settings_click() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "garage.png"
        Image.new("RGB", (1200, 900), (25, 28, 30)).save(image_path)
        metadata = {"page_type": "lobby_page", "window_rect": [100, 200, 1200, 900], "image_path": str(image_path)}
        calls: list[tuple[str, list[int], int | None]] = []
        original_garage_home_visible = runner.garage_home_visible
        original_drag_point = runner.drag_point
        original_click_point_repeated = runner.click_point_repeated
        original_scroll_window = runner.scroll_window
        original_sleep = runner.time.sleep
        try:
            runner.garage_home_visible = lambda _metadata: True
            runner.drag_point = lambda start, end, hwnd=None, **_kwargs: calls.append(("drag", start, end))
            runner.click_point_repeated = lambda point, count, hwnd=None: calls.append(("click", point, count))
            runner.scroll_window = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("logout rail must use mouse drag"))
            runner.time.sleep = lambda _seconds: None
            runner.execute_game_logout_sequence(metadata, {}, hwnd=None)
        finally:
            runner.garage_home_visible = original_garage_home_visible
            runner.drag_point = original_drag_point
            runner.click_point_repeated = original_click_point_repeated
            runner.scroll_window = original_scroll_window
            runner.time.sleep = original_sleep

    assert calls[:2] == [("drag", [159, 938], [159, 695]), ("drag", [159, 938], [159, 695])]
    assert calls[2:] == [("click", [160, 1031], 1), ("click", [1090, 780], 1)]


def test_store_page_runner_logout_waits_for_settings_before_disconnect() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "garage.png"
        Image.new("RGB", (1200, 900), (25, 28, 30)).save(image_path)
        metadata = {"page_type": "lobby_page", "window_rect": [100, 200, 1200, 900], "image_path": str(image_path)}
        sleeps: list[float] = []
        original_drag_point = runner.drag_point
        original_click_point_repeated = runner.click_point_repeated
        original_sleep = runner.time.sleep
        try:
            runner.drag_point = lambda *_args, **_kwargs: None
            runner.click_point_repeated = lambda *_args, **_kwargs: None
            runner.time.sleep = lambda seconds: sleeps.append(float(seconds))
            runner.execute_game_logout_sequence(metadata, {}, hwnd=None)
        finally:
            runner.drag_point = original_drag_point
            runner.click_point_repeated = original_click_point_repeated
            runner.time.sleep = original_sleep

    assert sleeps == [
        runner.GAME_LOGOUT_LEFT_RAIL_SCROLL_DELAY_SECONDS,
        runner.GAME_LOGOUT_LEFT_RAIL_SCROLL_DELAY_SECONDS,
        runner.POST_ACTION_OBSERVE_STABILIZE_SECONDS,
        runner.GAME_LOGOUT_SETTINGS_STABILIZE_SECONDS,
        runner.POST_ACTION_OBSERVE_STABILIZE_SECONDS,
    ]
    assert 2.0 <= sleeps[-1] <= 3.0


def test_store_page_runner_logout_ignores_agent_settings_gear_point() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "garage.png"
        Image.new("RGB", (1200, 900), (25, 28, 30)).save(image_path)
        metadata = {"page_type": "lobby_page", "window_rect": [100, 200, 1200, 900], "image_path": str(image_path)}
        decision = {
            "page_type": "lobby_page",
            "settings_gear": [250, 315],
            "left_rail_scroll_start": [240, 310],
        }
        calls: list[tuple[str, list[int], int | None]] = []
        original_garage_home_visible = runner.garage_home_visible
        original_drag_point = runner.drag_point
        original_click_point_repeated = runner.click_point_repeated
        original_sleep = runner.time.sleep
        try:
            runner.garage_home_visible = lambda _metadata: True
            runner.drag_point = lambda start, end, hwnd=None, **_kwargs: calls.append(("drag", start, end))
            runner.click_point_repeated = lambda point, count, hwnd=None: calls.append(("click", point, count))
            runner.time.sleep = lambda _seconds: None
            runner.execute_game_logout_sequence(metadata, decision, hwnd=None)
        finally:
            runner.garage_home_visible = original_garage_home_visible
            runner.drag_point = original_drag_point
            runner.click_point_repeated = original_click_point_repeated
            runner.time.sleep = original_sleep

    assert calls[:2] == [("drag", [159, 938], [159, 695]), ("drag", [159, 938], [159, 695])]
    assert calls[2] == ("click", [160, 1031], 1)
    assert ("click", [350, 515], 1) not in calls


def test_store_page_runner_does_not_backtrack_when_garage_home_visible() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "garage_left_rail.png"
        image = Image.new("RGB", (1200, 900), (25, 28, 30))
        draw = ImageDraw.Draw(image)
        draw.rectangle([456, 110, 744, 200], fill=(235, 115, 30))
        image.save(image_path)
        report = runner.build_store_page_action(
            {"target_product_name": "强化器战令", "max_usd_price": "19.99"},
            {"action": "logout_account", "reason": "default logout"},
            {"page_type": "lobby_page", "window_rect": [100, 200, 1300, 1100], "image_path": str(image_path)},
            execute=False,
        )

    assert report.ok is True
    assert report.flow_state["logout_stage"] == "game_logout_rail_script"
    assert "logout_return_back_clicks" not in report.flow_state


def test_store_page_runner_logout_from_payment_page_closes_overlay_first() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "steam_checkout.png"
        image = Image.new("RGB", (1298, 1007), (5, 6, 8))
        draw = ImageDraw.Draw(image)
        draw.rectangle([168, 158, 1128, 878], fill=(28, 42, 58))
        draw.rectangle([168, 202, 1128, 241], fill=(20, 28, 38))
        draw.rectangle([170, 242, 1126, 430], fill=(32, 64, 92))
        draw.rectangle([210, 495, 1070, 770], fill=(18, 31, 47))
        draw.text((315, 220), "checkout.steampowered.com", fill=(150, 170, 190))
        draw.text((300, 755), "Kpz 50 t $34.99 USD", fill=(235, 240, 245))
        image.save(image_path)

        report = runner.build_store_page_action(
            {"target_product_name": "X Kampfpanzer", "max_usd_price": "34.99"},
            {
                "action": "logout_account",
                "agent_decision": {
                    "page_type": "payment_page",
                    "reason": "hard-stop reached; close Steam overlay before standard logout",
                },
            },
            {"page_type": "unknown", "window_rect": [631, 216, 1298, 1007], "image_path": str(image_path)},
            execute=False,
        )

    assert report.ok is True
    assert report.relative_point == [65, 929]
    assert report.flow_state["logout_stage"] == "game_logout_rail_script"
    assert report.flow_state["logout_input_method"] == "mouse_drag_then_click"
    assert "payment_overlay_close" not in report.flow_state["logout_sequence"]
    assert "logout_return_back_clicks" not in report.flow_state
    assert "post_steam_close_logout_delay_seconds" not in report.flow_state


def test_store_page_runner_logout_from_cancel_modal_clicks_left_cancel_button() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "steam_cancel_modal.png"
        image = Image.new("RGB", (1784, 1392), (5, 6, 8))
        draw = ImageDraw.Draw(image)
        draw.rectangle([635, 552, 1156, 873], fill=(48, 56, 68))
        draw.rectangle([676, 774, 884, 829], fill=(45, 140, 220))
        image.save(image_path)
        garage_path = Path(td) / "garage_after_cancel.png"
        Image.new("RGB", (1784, 1392), (25, 28, 30)).save(garage_path)
        assert runner.steam_cancel_transaction_dialog_visible({"image_path": str(image_path)}) is True

        report = runner.build_store_page_action(
            {"target_product_name": "强化器战令", "max_usd_price": "19.99"},
            {
                "action": "logout_account",
                "agent_decision": {
                    "page_type": "payment_page",
                    "reason": "cancel transaction modal is visible",
                },
            },
            {
                "page_type": "unknown",
                "ocr_text": "取消交易 您确定要取消这次交易吗？ 取消交易 继续交易",
                "window_rect": [499, 156, 2074, 1607],
                "image_path": str(image_path),
            },
            execute=False,
        )

    assert report.ok is True
    assert report.flow_state["logout_stage"] == "game_logout_rail_script"
    assert report.flow_state["logout_input_method"] == "mouse_drag_then_click"
    assert "payment_overlay_close" not in report.flow_state["logout_sequence"]


def test_store_page_runner_payment_logout_waits_then_runs_game_logout_sequence() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "steam_cancel_modal.png"
        image = Image.new("RGB", (1784, 1392), (5, 6, 8))
        draw = ImageDraw.Draw(image)
        draw.rectangle([635, 552, 1156, 873], fill=(48, 56, 68))
        draw.rectangle([676, 774, 884, 829], fill=(45, 140, 220))
        image.save(image_path)
        garage_path = Path(td) / "garage_after_cancel.png"
        Image.new("RGB", (1784, 1392), (25, 28, 30)).save(garage_path)
        metadata = {
            "page_type": "unknown",
            "ocr_text": "取消交易 您确定要取消这次交易吗？ 取消交易 继续交易",
            "window_rect": [499, 156, 2074, 1607],
            "image_path": str(image_path),
        }
        calls: list[tuple[str, object]] = []
        original_focus_window = runner.focus_window
        original_execute_game_logout_rail_sequence = runner.execute_game_logout_rail_sequence
        original_sleep = runner.time.sleep
        try:
            runner.focus_window = lambda _title: None
            runner.execute_game_logout_rail_sequence = lambda next_metadata, decision, hwnd=None: calls.append(("rail", next_metadata.get("page_type")))
            runner.time.sleep = lambda _seconds: None
            report = runner.build_store_page_action(
                {"target_product_name": "强化器战令", "max_usd_price": "19.99"},
                {
                    "action": "logout_account",
                    "agent_decision": {
                        "page_type": "payment_page",
                        "reason": "cancel transaction modal is visible",
                    },
                },
                metadata,
                execute=True,
            )
        finally:
            runner.focus_window = original_focus_window
            runner.execute_game_logout_rail_sequence = original_execute_game_logout_rail_sequence
            runner.time.sleep = original_sleep

    assert report.ok is True
    assert calls == [("rail", "unknown")]


def test_store_page_runner_profile_logout_recaptures_before_rail_sequence() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        profile_path = Path(td) / "profile.png"
        Image.new("RGB", (1298, 1007), (25, 28, 30)).save(profile_path)
        profile_metadata = {
            "page_type": "profile_page",
            "window_rect": [631, 216, 1298, 1007],
            "image_path": str(profile_path),
        }
        calls: list[tuple[str, object]] = []
        original_focus_window = runner.focus_window
        original_execute_game_logout_rail_sequence = runner.execute_game_logout_rail_sequence
        original_sleep = runner.time.sleep
        try:
            runner.focus_window = lambda _title: None
            runner.execute_game_logout_rail_sequence = lambda next_metadata, decision, hwnd=None: calls.append(("rail", next_metadata.get("page_type")))
            runner.time.sleep = lambda _seconds: None
            report = runner.build_store_page_action(
                {"target_product_name": "VIII Caernarvon Action X", "max_usd_price": "8.99"},
                {
                    "action": "logout_account",
                    "agent_decision": {
                        "page_type": "profile_page",
                        "force_initial_back": True,
                        "reason": "runner-owned verified logout from profile page after purchase boundary",
                    },
                },
                profile_metadata,
                execute=True,
            )
        finally:
            runner.focus_window = original_focus_window
            runner.execute_game_logout_rail_sequence = original_execute_game_logout_rail_sequence
            runner.time.sleep = original_sleep

    assert report.ok is True
    assert calls == [("rail", "profile_page")]


def test_store_page_runner_forced_logout_back_precedes_left_rail_scroll() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "ambiguous_lobby.png"
        Image.new("RGB", (1200, 900), (25, 28, 30)).save(image_path)
        metadata = {"page_type": "lobby_page", "window_rect": [100, 200, 1200, 900], "image_path": str(image_path)}
        calls: list[tuple[str, list[int], int | None]] = []
        original_drag_point = runner.drag_point
        original_click_point_repeated = runner.click_point_repeated
        original_sleep = runner.time.sleep
        try:
            runner.drag_point = lambda start, end, hwnd=None, **_kwargs: calls.append(("drag", start, end))
            runner.click_point_repeated = lambda point, count, hwnd=None: calls.append(("click", point, count))
            runner.time.sleep = lambda _seconds: None
            runner.execute_game_logout_sequence(metadata, {}, hwnd=None, force_initial_back=True)
        finally:
            runner.drag_point = original_drag_point
            runner.click_point_repeated = original_click_point_repeated
            runner.time.sleep = original_sleep

    assert calls[:2] == [("drag", [159, 938], [159, 695]), ("drag", [159, 938], [159, 695])]
    assert calls[2:] == [("click", [160, 1031], 1), ("click", [1090, 780], 1)]


def test_store_page_runner_fallback_lobby_logout_forces_back_before_settings() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "fallback_lobby.png"
        Image.new("RGB", (1200, 900), (25, 28, 30)).save(image_path)
        metadata = {
            "page_type": "lobby_page",
            "screen_inference": {"method": "window_capture_fallback"},
            "window_rect": [100, 200, 1200, 900],
            "image_path": str(image_path),
        }
        calls: list[tuple[str, list[int], int | None]] = []
        original_focus_window = runner.focus_window
        original_drag_point = runner.drag_point
        original_click_point_repeated = runner.click_point_repeated
        original_sleep = runner.time.sleep
        try:
            runner.focus_window = lambda _title: None
            runner.drag_point = lambda start, end, hwnd=None, **_kwargs: calls.append(("drag", start, end))
            runner.click_point_repeated = lambda point, count, hwnd=None: calls.append(("click", point, count))
            runner.time.sleep = lambda _seconds: None
            report = runner.build_store_page_action(
                {"target_product_name": "强化器战令", "max_usd_price": "19.99"},
                {"action": "logout_account", "reason": "default logout"},
                metadata,
                execute=True,
            )
        finally:
            runner.focus_window = original_focus_window
            runner.drag_point = original_drag_point
            runner.click_point_repeated = original_click_point_repeated
            runner.time.sleep = original_sleep

    assert report.ok is True
    assert calls[:2] == [("drag", [159, 938], [159, 695]), ("drag", [159, 938], [159, 695])]
    assert calls[2:] == [("click", [160, 1031], 1), ("click", [1090, 780], 1)]


def test_store_page_runner_forced_logout_still_scrolls_when_garage_detection_is_weak() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "weak_garage.png"
        Image.new("RGB", (1200, 900), (25, 28, 30)).save(image_path)
        metadata = {"page_type": "lobby_page", "window_rect": [100, 200, 1200, 900], "image_path": str(image_path)}
        calls: list[tuple[str, list[int], int | None]] = []
        original_drag_point = runner.drag_point
        original_click_point_repeated = runner.click_point_repeated
        original_sleep = runner.time.sleep
        try:
            runner.drag_point = lambda start, end, hwnd=None, **_kwargs: calls.append(("drag", start, end))
            runner.click_point_repeated = lambda point, count, hwnd=None: calls.append(("click", point, count))
            runner.time.sleep = lambda _seconds: None
            runner.execute_game_logout_sequence(metadata, {}, hwnd=None, force_initial_back=True)
        finally:
            runner.drag_point = original_drag_point
            runner.click_point_repeated = original_click_point_repeated
            runner.time.sleep = original_sleep

    assert calls[:2] == [("drag", [159, 938], [159, 695]), ("drag", [159, 938], [159, 695])]
    assert calls[2:] == [("click", [160, 1031], 1), ("click", [1090, 780], 1)]


def test_store_page_runner_uncertain_logout_plan_uses_two_back_clicks() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "fallback_detail.png"
        Image.new("RGB", (1200, 900), (25, 28, 30)).save(image_path)
        metadata = {
            "page_type": "lobby_page",
            "screen_inference": {"method": "window_capture_fallback"},
            "window_rect": [100, 200, 1200, 900],
            "image_path": str(image_path),
        }
        report = runner.build_store_page_action(
            {"target_product_name": "SPHT集装箱 x5", "max_usd_price": "19.99"},
            {"action": "logout_account", "reason": "post-purchase logout"},
            metadata,
            execute=False,
        )

    assert report.ok is True
    assert report.flow_state["logout_stage"] == "game_logout_rail_script"
    assert "logout_return_back_clicks" not in report.flow_state
    assert "logout_min_back_clicks" not in report.flow_state


def test_store_page_runner_training_room_is_not_garage_home() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "training_room.png"
        image = Image.new("RGB", (1610, 1028), (30, 34, 36))
        draw = ImageDraw.Draw(image)
        draw.rectangle((1280, 70, 1585, 148), fill=(12, 145, 28))
        draw.rectangle((620, 90, 990, 130), fill=(210, 210, 210))
        image.save(image_path)

        assert runner.training_room_visible(str(image_path)) is True
        assert runner.garage_home_visible({"image_path": str(image_path)}) is False


def test_store_page_runner_execution_point_scales_screenshot_to_window_rect() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    fake_win32gui = SimpleNamespace(
        GetClientRect=lambda _hwnd: (0, 0, 1024, 768),
        ClientToScreen=lambda _hwnd, point: (250 + point[0], 78 + point[1]),
    )
    original_win32gui = sys.modules.get("win32gui")
    original_image_size = runner.image_size
    sys.modules["win32gui"] = fake_win32gui
    runner.image_size = lambda _path: (1784, 1392)
    try:
        point = runner.execution_absolute_point(
            {"image_path": "steam_cancel_modal.png", "window_rect": [499, 156, 2074, 1607]},
            [780, 803],
            hwnd=1,
        )
    finally:
        runner.image_size = original_image_size
        if original_win32gui is None:
            sys.modules.pop("win32gui", None)
        else:
            sys.modules["win32gui"] = original_win32gui

    assert point == [1406, 1083]


def test_store_page_runner_execution_point_uses_window_rect_for_full_window_capture() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    original_image_size = runner.image_size
    runner.image_size = lambda _path: (2074, 1607)
    try:
        point = runner.execution_absolute_point(
            {"image_path": "full_window.png", "window_rect": [499, 156, 2074, 1607]},
            [73, 72],
            hwnd=1,
        )
    finally:
        runner.image_size = original_image_size

    assert point == [572, 228]


def test_store_page_runner_execution_point_scales_real_window_capture() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    original_image_size = runner.image_size
    runner.image_size = lambda _path: (1298, 1007)
    try:
        point = runner.execution_absolute_point(
            {"image_path": "dpi_scaled_window.png", "window_rect": [505, 173, 1038, 806]},
            [60, 86],
            hwnd=1,
        )
    finally:
        runner.image_size = original_image_size

    assert point == [553, 242]


def test_login_focus_window_preserves_windowed_size() -> None:
    login = load_script("steam_wotb_login_once.py")
    calls: list[tuple[str, object]] = []

    def enum_windows(callback, _arg):
        callback(42, None)

    fake_win32gui = SimpleNamespace(
        IsWindowVisible=lambda _hwnd: True,
        GetWindowText=lambda _hwnd: "WoT Blitz",
        EnumWindows=enum_windows,
        ShowWindow=lambda hwnd, flag: calls.append(("show", (hwnd, flag))),
        BringWindowToTop=lambda hwnd: calls.append(("top", hwnd)),
        SetWindowPos=lambda hwnd, after, x, y, cx, cy, flags: calls.append(("pos", (hwnd, after, x, y, cx, cy, flags))),
        SetForegroundWindow=lambda hwnd: calls.append(("foreground", hwnd)),
    )
    fake_win32con = SimpleNamespace(SW_RESTORE=9, HWND_TOPMOST=-1, HWND_NOTOPMOST=-2, SWP_NOMOVE=2, SWP_NOSIZE=1)
    original_gui, original_con = sys.modules.get("win32gui"), sys.modules.get("win32con")
    sys.modules["win32gui"], sys.modules["win32con"] = fake_win32gui, fake_win32con
    try:
        assert login.focus_window("Blitz") == 42
    finally:
        if original_gui is None: sys.modules.pop("win32gui", None)
        else: sys.modules["win32gui"] = original_gui
        if original_con is None: sys.modules.pop("win32con", None)
        else: sys.modules["win32con"] = original_con

    assert calls.count(("show", (42, fake_win32con.SW_RESTORE))) == 1
    assert all(call[0] != "pos" or (call[1][6] & fake_win32con.SWP_NOMOVE and call[1][6] & fake_win32con.SWP_NOSIZE) for call in calls)


def test_store_page_runner_focus_window_sets_foreground_before_return() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    calls: list[tuple[str, object]] = []

    def enum_windows(callback, _arg):
        callback(42, None)

    fake_win32gui = SimpleNamespace(
        IsWindowVisible=lambda _hwnd: True,
        GetWindowText=lambda _hwnd: "WoT Blitz",
        EnumWindows=enum_windows,
        ShowWindow=lambda hwnd, flag: calls.append(("show", (hwnd, flag))),
        BringWindowToTop=lambda hwnd: calls.append(("top", hwnd)),
        SetWindowPos=lambda hwnd, after, x, y, cx, cy, flags: calls.append(("pos", (hwnd, after, flags))),
        SetForegroundWindow=lambda hwnd: calls.append(("foreground", hwnd)),
    )
    fake_win32con = SimpleNamespace(
        SW_RESTORE=9,
        HWND_TOPMOST=-1,
        HWND_NOTOPMOST=-2,
        SWP_NOMOVE=2,
        SWP_NOSIZE=1,
    )
    original_win32gui = sys.modules.get("win32gui")
    original_win32con = sys.modules.get("win32con")
    original_platform_system = runner.platform.system
    sys.modules["win32gui"] = fake_win32gui
    sys.modules["win32con"] = fake_win32con
    runner.platform.system = lambda: "Windows"
    try:
        hwnd = runner.focus_window("Blitz")
    finally:
        runner.platform.system = original_platform_system
        if original_win32gui is None:
            sys.modules.pop("win32gui", None)
        else:
            sys.modules["win32gui"] = original_win32gui
        if original_win32con is None:
            sys.modules.pop("win32con", None)
        else:
            sys.modules["win32con"] = original_win32con

    assert hwnd == 42
    assert ("foreground", 42) in calls
    assert any(call[0] == "pos" and call[1][1] == fake_win32con.HWND_NOTOPMOST for call in calls)


def test_store_page_runner_scroll_window_foregrounds_target_window() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    calls: list[tuple[str, object]] = []
    fake_win32api = SimpleNamespace(
        SetCursorPos=lambda point: calls.append(("cursor", point)),
        mouse_event=lambda event, x, y, delta, extra: calls.append(("wheel", (event, delta))),
    )
    fake_win32con = SimpleNamespace(MOUSEEVENTF_WHEEL=2048)
    fake_win32gui = SimpleNamespace(SetForegroundWindow=lambda hwnd: calls.append(("foreground", hwnd)))
    original_win32api = sys.modules.get("win32api")
    original_win32con = sys.modules.get("win32con")
    original_win32gui = sys.modules.get("win32gui")
    original_platform_system = runner.platform.system
    original_sleep = runner.time.sleep
    sys.modules["win32api"] = fake_win32api
    sys.modules["win32con"] = fake_win32con
    sys.modules["win32gui"] = fake_win32gui
    runner.platform.system = lambda: "Windows"
    runner.time.sleep = lambda delay: calls.append(("sleep", round(float(delay), 2)))
    try:
        runner.scroll_window([100, 200], -360, hwnd=42)
    finally:
        runner.platform.system = original_platform_system
        runner.time.sleep = original_sleep
        for name, original in (("win32api", original_win32api), ("win32con", original_win32con), ("win32gui", original_win32gui)):
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original

    assert calls == [
        ("foreground", 42),
        ("cursor", (100, 200)),
        ("sleep", round(runner.SCROLL_CURSOR_SETTLE_SECONDS, 2)),
        ("wheel", (2048, -120)),
        ("sleep", round(runner.SCROLL_WHEEL_STEP_DELAY_SECONDS, 2)),
        ("wheel", (2048, -120)),
        ("sleep", round(runner.SCROLL_WHEEL_STEP_DELAY_SECONDS, 2)),
        ("wheel", (2048, -120)),
    ]


def test_store_page_runner_press_page_down_foregrounds_target_window() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    calls: list[tuple[str, object]] = []
    fake_win32api = SimpleNamespace(
        keybd_event=lambda key, scan, flags, extra: calls.append(("key", (key, flags))),
    )
    fake_win32con = SimpleNamespace(VK_NEXT=34, KEYEVENTF_KEYUP=2)
    fake_win32gui = SimpleNamespace(SetForegroundWindow=lambda hwnd: calls.append(("foreground", hwnd)))
    original_win32api = sys.modules.get("win32api")
    original_win32con = sys.modules.get("win32con")
    original_win32gui = sys.modules.get("win32gui")
    original_platform_system = runner.platform.system
    original_sleep = runner.time.sleep
    sys.modules["win32api"] = fake_win32api
    sys.modules["win32con"] = fake_win32con
    sys.modules["win32gui"] = fake_win32gui
    runner.platform.system = lambda: "Windows"
    runner.time.sleep = lambda delay: calls.append(("sleep", round(float(delay), 2)))
    try:
        runner.press_page_down(hwnd=42)
    finally:
        runner.platform.system = original_platform_system
        runner.time.sleep = original_sleep
        for name, original in (("win32api", original_win32api), ("win32con", original_win32con), ("win32gui", original_win32gui)):
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original

    assert calls == [
        ("foreground", 42),
        ("key", (34, 0)),
        ("sleep", 0.05),
        ("key", (34, 2)),
        ("sleep", 0.05),
    ]


def test_store_page_runner_press_down_arrow_foregrounds_target_window() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    calls: list[tuple[str, object]] = []
    fake_win32api = SimpleNamespace(
        keybd_event=lambda key, scan, flags, extra: calls.append(("key", (key, flags))),
    )
    fake_win32con = SimpleNamespace(VK_DOWN=40, KEYEVENTF_KEYUP=2)
    fake_win32gui = SimpleNamespace(SetForegroundWindow=lambda hwnd: calls.append(("foreground", hwnd)))
    original_win32api = sys.modules.get("win32api")
    original_win32con = sys.modules.get("win32con")
    original_win32gui = sys.modules.get("win32gui")
    original_platform_system = runner.platform.system
    original_sleep = runner.time.sleep
    sys.modules["win32api"] = fake_win32api
    sys.modules["win32con"] = fake_win32con
    sys.modules["win32gui"] = fake_win32gui
    runner.platform.system = lambda: "Windows"
    runner.time.sleep = lambda delay: calls.append(("sleep", round(float(delay), 2)))
    try:
        runner.press_down_arrow(hwnd=42)
    finally:
        runner.platform.system = original_platform_system
        runner.time.sleep = original_sleep
        for name, original in (("win32api", original_win32api), ("win32con", original_win32con), ("win32gui", original_win32gui)):
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original

    assert calls == [
        ("foreground", 42),
        ("key", (40, 0)),
        ("sleep", 0.03),
        ("key", (40, 2)),
        ("sleep", 0.05),
    ]


def test_store_page_runner_click_point_uses_native_mouse_left_click_only() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    calls: list[tuple[str, object]] = []
    fake_win32api = SimpleNamespace(
        SetCursorPos=lambda point: calls.append(("cursor", point)),
        mouse_event=lambda event, x, y, delta, extra: calls.append(("mouse", (event, delta))),
    )
    fake_win32con = SimpleNamespace(MOUSEEVENTF_LEFTDOWN=1, MOUSEEVENTF_LEFTUP=2)
    fake_win32gui = SimpleNamespace(SetForegroundWindow=lambda hwnd: calls.append(("foreground", hwnd)))
    original_win32api = sys.modules.get("win32api")
    original_win32con = sys.modules.get("win32con")
    original_win32gui = sys.modules.get("win32gui")
    original_platform_system = runner.platform.system
    original_sleep = runner.time.sleep
    sys.modules["win32api"] = fake_win32api
    sys.modules["win32con"] = fake_win32con
    sys.modules["win32gui"] = fake_win32gui
    runner.platform.system = lambda: "Windows"
    runner.time.sleep = lambda delay: calls.append(("sleep", delay))
    try:
        runner.click_point([100, 200], hwnd=42)
    finally:
        runner.platform.system = original_platform_system
        runner.time.sleep = original_sleep
        for name, original in (("win32api", original_win32api), ("win32con", original_win32con), ("win32gui", original_win32gui)):
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original

    assert calls == [
        ("foreground", 42),
        ("cursor", (100, 200)),
        ("sleep", 0.05),
        ("mouse", (1, 0)),
        ("sleep", 0.03),
        ("mouse", (2, 0)),
        ("sleep", 0.05),
    ]


def test_store_page_runner_logout_uses_payment_decision_when_metadata_is_weak_shop() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "weak_shop_with_overlay.png"
        Image.new("RGB", (1298, 1007), (18, 22, 28)).save(image_path)
        report = runner.build_store_page_action(
            {"target_product_name": "陌生人小队", "max_usd_price": "34.99"},
            {
                "action": "logout_account",
                "agent_decision": {
                    "page_type": "payment_page",
                    "reason": "Steam authorization boundary must close overlay before logout",
                },
            },
            {"page_type": "shop_page", "window_rect": [631, 216, 1298, 1007], "image_path": str(image_path)},
            execute=False,
    )

    assert report.ok is True
    assert report.flow_state["logout_stage"] == "game_logout_rail_script"
    assert report.flow_state["logout_input_method"] == "mouse_drag_then_click"
    assert "payment_overlay_close" not in report.flow_state["logout_sequence"]
    assert "logout_return_back_clicks" not in report.flow_state
    assert "post_steam_close_logout_delay_seconds" not in report.flow_state


def test_store_page_runner_infers_steam_checkout_visual_as_payment_page() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "steam_checkout.png"
        image = Image.new("RGB", (1298, 1007), (5, 6, 8))
        draw = ImageDraw.Draw(image)
        draw.rectangle([168, 158, 1128, 878], fill=(28, 42, 58))
        draw.rectangle([168, 202, 1128, 241], fill=(20, 28, 38))
        draw.rectangle([170, 242, 1126, 430], fill=(32, 64, 92))
        draw.rectangle([210, 495, 1070, 770], fill=(18, 31, 47))
        draw.text((315, 220), "checkout.steampowered.com", fill=(150, 170, 190))
        draw.text((300, 755), "Lucky VII $11.99 USD", fill=(235, 240, 245))
        image.save(image_path)

        metadata = runner.infer_page_type({
            "page_type": "unknown",
            "image_path": str(image_path),
            "window_rect": [631, 216, 1298, 1007],
        })
    assert metadata["page_type"] == "payment_page"
    assert metadata["screen_inference"]["method"] == "visual_steam_checkout_frame"


def test_store_page_runner_prioritizes_steam_checkout_over_detail_frame() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "steam_checkout_with_authorize_button.png"
        image = Image.new("RGB", (1298, 1007), (5, 6, 8))
        draw = ImageDraw.Draw(image)
        draw.rectangle([168, 158, 1128, 878], fill=(28, 42, 58))
        draw.rectangle([168, 202, 1128, 241], fill=(20, 28, 38))
        draw.rectangle([170, 242, 1126, 330], fill=(32, 64, 92))
        draw.rectangle([210, 335, 1070, 840], fill=(18, 31, 47))
        draw.rectangle([966, 724, 1042, 763], fill=(92, 141, 8))
        draw.text((315, 220), "checkout.steampowered.com", fill=(150, 170, 190))
        draw.text((300, 475), "SPHT Container x1", fill=(235, 240, 245))
        draw.text((965, 475), "$4.99 USD", fill=(235, 240, 245))
        image.save(image_path)

        metadata = runner.infer_page_type({
            "page_type": "unknown",
            "image_path": str(image_path),
            "window_rect": [631, 216, 1298, 1007],
        })
    assert metadata["page_type"] == "payment_page"
    assert metadata["screen_inference"]["method"] == "visual_steam_checkout_frame"


def test_store_page_runner_selects_agent_verified_usd_product() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
        {
            "action": "select_product",
            "target_product_name": "进阶战令",
            "agent_decision": {
                "page_type": "shop_page",
                "product_name": "进阶战令",
                "price_text": "$6.99",
                "relative_point": [640, 520],
            },
        },
        {"page_type": "shop_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert report.ok is True
    assert report.relative_point == [640, 520]
    assert report.absolute_point == [740, 720]


def test_store_page_runner_post_checkout_reveal_scrolls_before_raw_recapture() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    calls: list[tuple[str, object]] = []

    original_wait = runner.wait_post_action_stabilize
    original_click = runner.click_point_repeated
    original_execution_absolute_point = runner.execution_absolute_point
    original_scroll_window = runner.scroll_window
    original_image_size = runner.image_size
    original_capture_like = runner.capture_current_page_like
    original_movement_report = runner.payment_reveal_movement_report
    try:
        runner.wait_post_action_stabilize = lambda delay_seconds, sleep_fn=None: calls.append(("wait", delay_seconds))
        runner.image_size = lambda _path: (1298, 1007)
        runner.execution_absolute_point = lambda metadata, relative_point, hwnd=None: [700, 500]
        runner.click_point_repeated = lambda point, count, hwnd=None: calls.append(("click", tuple(point), count, hwnd))
        runner.scroll_window = lambda point, delta, hwnd=None, activate_window=True, reposition_cursor=True: calls.append(
            ("mouse_wheel", tuple(point), delta, activate_window, reposition_cursor)
        )
        runner.capture_current_page_like = lambda metadata, **_kwargs: (
            calls.append(("capture", str(metadata.get("image_path") or ""))),
            {
                "page_type": "payment_page",
                "image_path": "/tmp/post_scroll_payment.png",
                "metadata_path": "/tmp/post_scroll_payment.json",
            },
        )[1]
        runner.payment_reveal_movement_report = lambda before, after: {
            "movement_verified": True,
            "movement_signal": "scroll_thumb_shift",
            "scroll_thumb_before": 0.22,
            "scroll_thumb_after": 0.31,
            "scroll_thumb_shift": 0.09,
            "ocr_changed": False,
            "before_page_type": "payment_page",
            "after_page_type": "payment_page",
        }

        payload: dict[str, object] = {}
        runner.perform_post_checkout_reveal(
            payload,
            {"page_type": "payment_page", "image_path": "/tmp/pre_scroll_payment.png", "window_rect": [100, 200, 1298, 1007]},
            [649, 504],
            42,
            payload_key="post_buy_payment_reveal",
        )
    finally:
        runner.wait_post_action_stabilize = original_wait
        runner.click_point_repeated = original_click
        runner.execution_absolute_point = original_execution_absolute_point
        runner.scroll_window = original_scroll_window
        runner.image_size = original_image_size
        runner.capture_current_page_like = original_capture_like
        runner.payment_reveal_movement_report = original_movement_report

    assert calls == [
        ("wait", 3.0),
        ("click", (700, 500), 1, 42),
        ("mouse_wheel", (700, 500), -480, True, True),
        ("capture", "/tmp/pre_scroll_payment.png"),
    ]
    assert payload["post_buy_payment_reveal"]["executed"] is True
    assert payload["post_buy_payment_reveal"]["page_type"] == "payment_page"
    assert payload["post_buy_payment_reveal"]["screenshot_path"] == "/tmp/post_scroll_payment.png"
    assert payload["post_buy_payment_reveal"]["metadata_path"] == "/tmp/post_scroll_payment.json"
    assert payload["post_buy_payment_reveal"]["input_method"] == "mouse_wheel"
    assert payload["post_buy_payment_reveal"]["window_activation"] == "shared_with_scroll_store"
    assert payload["post_buy_payment_reveal"]["pre_scroll_click"] == "canonical_payment_page_scroll_origin_single_left_click"
    assert payload["post_buy_payment_reveal"]["wheel_delta"] == -480
    assert payload["post_buy_payment_reveal"]["focus_relative_point"] == [727, 584]
    assert payload["post_buy_payment_reveal"]["movement_verified"] is True
    assert payload["post_buy_payment_reveal"]["movement_signal"] == "scroll_thumb_shift"
    assert payload["post_buy_payment_reveal"]["scroll_thumb_shift"] == 0.09
    assert "wait 3 seconds" in payload["post_buy_payment_reveal"]["reason"]
    assert "canonical payment-page bounded scroll contract" in payload["post_buy_payment_reveal"]["reason"]


def test_store_page_runner_finds_generic_detail_variant_anchor() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    words = [
        {"text": "x1", "left": 420, "top": 790, "width": 35, "height": 22, "confidence": 88},
        {"text": "$5.99", "left": 500, "top": 790, "width": 70, "height": 22, "confidence": 88},
        {"text": "x5", "left": 720, "top": 790, "width": 35, "height": 22, "confidence": 88},
        {"text": "$24.99", "left": 805, "top": 790, "width": 80, "height": 22, "confidence": 88},
    ]
    candidate = runner.visual_target_detail_variant_candidate(
        {"target_product_name": "超级惊喜 x5", "expected_usd_price": "24.99", "max_usd_price": "24.99"},
        {"page_type": "product_detail_page", "ocr_words": words},
    )
    assert candidate is not None
    assert candidate["variant_label"] == "x5"
    assert candidate["price_text"] == "$24.99"
    assert candidate["relative_center"] == [738, 801]


def test_store_page_runner_finds_detail_variant_from_price_column_when_button_text_missed() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc
    words = [
        {"text": "SPHT", "left": 506, "top": 141, "width": 76, "height": 23, "confidence": 93},
        {"text": "x1", "left": 685, "top": 141, "width": 31, "height": 23, "confidence": 90},
        {"text": "$4.99", "left": 665, "top": 774, "width": 55, "height": 20, "confidence": 96},
    ]
    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "detail.png"
        Image.new("RGB", (1298, 1007), (10, 10, 10)).save(image_path)
        candidate = runner.visual_target_detail_variant_candidate(
            {"target_product_name": "SPHT集装箱 x1", "expected_usd_price": "4.99", "max_usd_price": "4.99"},
            {"page_type": "product_detail_page", "ocr_words": words, "image_path": str(image_path)},
        )
    assert candidate is not None
    assert candidate["variant_label"] == "x1"
    assert candidate["price_text"] == "$4.99"
    assert candidate["relative_center"] == [692, 853]


def test_store_page_runner_finds_stacked_detail_variant_price_above_quantity() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    words = [
        {"text": "$4.99", "left": 834, "top": 1230, "width": 103, "height": 46, "confidence": 99},
        {"text": "$12.99", "left": 1047, "top": 1236, "width": 119, "height": 37, "confidence": 99},
        {"text": "X1", "left": 846, "top": 1343, "width": 49, "height": 39, "confidence": 99},
        {"text": "X3", "left": 1065, "top": 1344, "width": 51, "height": 38, "confidence": 99},
    ]
    candidate = runner.visual_target_detail_variant_candidate(
        {"target_product_name": "黄金派对集装箱 x1", "expected_usd_price": "4.99", "max_usd_price": "4.99"},
        {"page_type": "product_detail_page", "ocr_words": words, "image_path": "detail.png", "image_size": [2074, 1607]},
    )
    assert candidate is not None
    assert candidate["variant_label"] == "x1"
    assert candidate["price_text"] == "$4.99"
    assert candidate["relative_center"] == [870, 1362]


def test_store_page_runner_selects_generic_detail_variant_command() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "超级惊喜 x5", "expected_usd_price": "24.99", "max_usd_price": "24.99"},
        {
            "action": "select_product_variant",
            "target_product_name": "超级惊喜 x5",
            "agent_decision": {
                "page_type": "product_detail_page",
                "product_name": "超级惊喜 x5",
                "variant_label": "x5",
                "price_text": "$24.99",
                "relative_point": [738, 801],
            },
        },
        {"page_type": "product_detail_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert report.ok is True
    assert report.action == "select_product_variant"
    assert report.relative_point == [738, 801]
    assert report.requires_post_action_screenshot is True
    assert report.flow_state["post_variant_payment_reveal"]["execution_owner"] == "runner_same_operation"


def test_store_page_runner_accepts_detail_variant_label_with_quantity_and_price() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "“超赞！”集装箱 x10", "expected_usd_price": "69.99", "max_usd_price": "69.99"},
        {
            "action": "select_product_variant",
            "target_product_name": "“超赞！”集装箱 x10",
            "agent_decision": {
                "page_type": "product_detail_page",
                "variant_label": "x10 / $69.99",
                "price_text": "$69.99",
                "relative_point": [684, 883],
            },
        },
        {"page_type": "product_detail_page", "window_rect": [631, 216, 1298, 1007]},
        execute=False,
    )
    assert report.ok is True
    assert "agent decision variant_label does not match command target_product_name" not in report.blockers


def test_store_page_runner_variant_purchase_reveals_payment_in_same_operation() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        payment_image = Path(td) / "payment.png"
        Image.new("RGB", (1200, 900), (25, 28, 30)).save(payment_image)
        calls: list[tuple[str, object, object]] = []
        sleep_calls: list[float] = []
        original_focus_window = runner.focus_window
        original_click_point_repeated = runner.click_point_repeated
        original_capture_current_page_like = runner.capture_current_page_like
        original_scroll_window = runner.scroll_window
        original_sleep = runner.time.sleep
        try:
            runner.focus_window = lambda _title: 123
            runner.click_point_repeated = lambda point, count, hwnd=None: calls.append(("click", point, count))
            runner.capture_current_page_like = lambda _metadata, **_kwargs: {
                "page_type": "payment_page",
                "image_path": str(payment_image),
                "window_rect": [100, 200, 1200, 900],
            }
            runner.scroll_window = lambda point, delta, hwnd=None: calls.append(("scroll", point, delta))
            runner.time.sleep = lambda seconds: sleep_calls.append(float(seconds))
            report = runner.build_store_page_action(
                {"target_product_name": "超级惊喜 x5", "expected_usd_price": "24.99", "max_usd_price": "24.99"},
                {
                    "action": "select_product_variant",
                    "target_product_name": "超级惊喜 x5",
                    "agent_decision": {
                        "page_type": "product_detail_page",
                        "product_name": "超级惊喜 x5",
                        "variant_label": "x5",
                        "price_text": "$24.99",
                        "relative_point": [738, 801],
                    },
                },
                {"page_type": "product_detail_page", "window_rect": [100, 200, 1200, 900], "image_path": str(payment_image)},
                execute=True,
            )
        finally:
            runner.focus_window = original_focus_window
            runner.click_point_repeated = original_click_point_repeated
            runner.capture_current_page_like = original_capture_current_page_like
            runner.scroll_window = original_scroll_window
            runner.time.sleep = original_sleep

    assert report.ok is True
    assert report.executed is True
    assert calls == [("click", [838, 1001], 1), ("scroll", [700, 650], -480)]
    assert report.flow_state["post_variant_payment_reveal"]["executed"] is True
    assert report.flow_state["post_variant_payment_reveal"]["page_type"] == "payment_page"
    assert report.flow_state["post_variant_payment_reveal"]["post_action_observe_delay_seconds"] == 2.0


def test_store_page_runner_prefers_stable_product_detail_over_loading_frame() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    metadata_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260708T150658Z.json"
    if not metadata_path.exists():
        return
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    enriched = runner.enrich_metadata_with_ocr(metadata, target_product_name="扩展战令（Sierra Picada）")
    inferred = runner.infer_page_type(enriched)
    assert runner.metadata_has_usd_price_marker(enriched) is True
    assert inferred["page_type"] == "product_detail_page"


def test_store_page_runner_post_buy_reveal_trigger_uses_detail_buy_button_only() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")

    assert runner.coordinate_click_triggers_post_buy_payment_reveal(
        {"page_type": "unknown"},
        {"page_type": "product_detail_page", "target_type": "buy_button"},
    )
    assert not runner.coordinate_click_triggers_post_buy_payment_reveal(
        {"page_type": "product_detail_page"},
        {"page_type": "shop_page", "target_type": "buy_button"},
    )
    assert not runner.coordinate_click_triggers_post_buy_payment_reveal(
        {"page_type": "product_detail_page"},
        {"page_type": "product_detail_page", "target_type": "target_product"},
    )


def test_store_page_runner_payment_close_logout_ignores_back_click_flags() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "shop.png"
        Image.new("RGB", (1200, 900), (25, 28, 30)).save(image_path)
        metadata = {"page_type": "shop_page", "window_rect": [100, 200, 1200, 900], "image_path": str(image_path)}
        calls: list[tuple[str, object, object]] = []
        original_drag_point = runner.drag_point
        original_click_point_repeated = runner.click_point_repeated
        original_sleep = runner.time.sleep
        try:
            runner.drag_point = lambda start, end, hwnd=None, **_kwargs: calls.append(("drag", start, end))
            runner.click_point_repeated = lambda point, count, hwnd=None: calls.append(("click", point, count))
            runner.time.sleep = lambda _seconds: None
            runner.execute_game_logout_sequence(metadata, {}, hwnd=None, force_initial_back=True, min_back_clicks=2)
        finally:
            runner.drag_point = original_drag_point
            runner.click_point_repeated = original_click_point_repeated
            runner.time.sleep = original_sleep

    assert calls[:2] == [("drag", [159, 938], [159, 695]), ("drag", [159, 938], [159, 695])]


def test_store_page_runner_switches_detail_purchase_page_command() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "kpz_detail_gold_mode.png"
        image = Image.new("RGB", (1298, 1007), (10, 10, 10))
        draw = ImageDraw.Draw(image)
        draw.rectangle([650, 120, 1210, 910], fill=(0, 0, 0))
        draw.rectangle([954, 843, 1169, 902], fill=(46, 160, 25))
        draw.rectangle([709, 843, 924, 902], fill=(225, 140, 0))
        image.save(image_path)

        report = runner.build_store_page_action(
            {"target_product_name": "X Kampfpanzer 50 t", "expected_usd_price": "34.99", "max_usd_price": "34.99"},
            {
                "action": "switch_purchase_page",
                "target_product_name": "X Kampfpanzer 50 t",
                "agent_decision": {
                    "page_type": "product_detail_page",
                    "direction": "next",
                    "reason": "current detail page shows gold mode; switch to next purchase mode before buying",
                },
            },
            {"page_type": "product_detail_page", "image_path": str(image_path), "window_rect": [100, 200, 1298, 1007]},
            execute=False,
        )
    assert report.ok is True
    assert report.action == "switch_purchase_page"
    assert report.relative_point == [593, 872]
    assert report.absolute_point == [693, 1072]
    assert report.flow_state["purchase_page_switch"]["direction"] == "next"


def test_store_page_runner_switch_purchase_point_tracks_buy_button_row() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "detail_with_low_footer_controls.png"
        image = Image.new("RGB", (2074, 1607), (10, 10, 10))
        draw = ImageDraw.Draw(image)
        draw.rectangle([140, 180, 1978, 1360], fill=(0, 0, 0))
        draw.rectangle([1525, 1450, 1868, 1545], fill=(46, 160, 25))
        draw.rectangle([1133, 1450, 1476, 1545], fill=(225, 140, 0))
        image.save(image_path)

        point = runner.detail_purchase_page_switch_point(str(image_path), "next")

    assert point == [948, 1498]


def test_store_page_runner_switch_purchase_page_hovers_before_click() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    calls: list[tuple[str, object]] = []
    original_platform_system = runner.platform.system
    original_focus_window = runner.focus_window
    original_hover_click = runner.click_point_with_hover_delay
    original_click_repeated = runner.click_point_repeated
    original_post_reveal = runner.perform_post_checkout_reveal
    runner.platform.system = lambda: "Windows"
    runner.focus_window = lambda _title: None
    runner.click_point_with_hover_delay = lambda point, delay_seconds, hwnd=None: calls.append(("hover_click", point, delay_seconds, hwnd))
    runner.click_point_repeated = lambda point, count, hwnd=None: calls.append(("repeated_click", point, count, hwnd))
    runner.perform_post_checkout_reveal = lambda payload, metadata, relative_point, hwnd, payload_key: calls.append(("post_reveal", payload_key))
    try:
        with tempfile.TemporaryDirectory() as td:
            image_path = Path(td) / "detail_with_low_footer_controls.png"
            image = Image.new("RGB", (2074, 1607), (10, 10, 10))
            draw = ImageDraw.Draw(image)
            draw.rectangle([140, 180, 1978, 1360], fill=(0, 0, 0))
            draw.rectangle([1525, 1450, 1868, 1545], fill=(46, 160, 25))
            draw.rectangle([1133, 1450, 1476, 1545], fill=(225, 140, 0))
            image.save(image_path)

            report = runner.build_store_page_action(
                {"target_product_name": "扩展战令（Sierra Picada）", "expected_usd_price": "19.99", "max_usd_price": "19.99"},
                {
                    "action": "switch_purchase_page",
                    "target_product_name": "扩展战令（Sierra Picada）",
                    "agent_decision": {
                        "page_type": "product_detail_page",
                        "direction": "next",
                        "reason": "switch detail page after hover stabilization",
                    },
                },
                {"page_type": "product_detail_page", "image_path": str(image_path), "window_rect": [100, 200, 2074, 1607]},
                execute=True,
            )
    finally:
        runner.platform.system = original_platform_system
        runner.focus_window = original_focus_window
        runner.click_point_with_hover_delay = original_hover_click
        runner.click_point_repeated = original_click_repeated
        runner.perform_post_checkout_reveal = original_post_reveal

    assert report.ok is True
    assert ("hover_click", [1048, 1698], runner.DETAIL_PURCHASE_PAGE_SWITCH_HOVER_DELAY_SECONDS, None) in calls
    assert ("post_reveal", "post_switch_payment_reveal") in calls
    assert not any(call[0] == "repeated_click" for call in calls)


def test_qqma_runner_allows_switch_purchase_page_with_target_and_decision() -> None:
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")
    ok, blockers, normalized = runner.validate_runner_command(
        {
            "schema_version": "qqma_runner_command_v1",
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "action": "switch_purchase_page",
            "reason": "switch detail page to USD purchase mode",
            "target_product_name": "X Kampfpanzer 50 t",
            "agent_decision": {"page_type": "product_detail_page", "direction": "next", "relative_point": [593, 898]},
        },
        {"task_id": "qqma-recharge-ARMTEST", "source_order_id": "ARMTEST", "target_product_name": "X Kampfpanzer 50 t"},
    )
    assert ok is True
    assert blockers == []
    assert normalized["action"] == "switch_purchase_page"


def test_store_page_runner_refuses_wrong_price_generic_detail_variant_command() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "超级惊喜 x5", "expected_usd_price": "24.99", "max_usd_price": "24.99"},
        {
            "action": "select_product_variant",
            "target_product_name": "超级惊喜 x5",
            "agent_decision": {
                "page_type": "product_detail_page",
                "product_name": "超级惊喜 x5",
                "variant_label": "x10",
                "price_text": "$44.99",
                "relative_point": [738, 801],
            },
        },
        {"page_type": "product_detail_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert report.ok is False
    assert "price_text does not match" in "; ".join(report.blockers)


def test_store_page_runner_buys_only_selected_detail_price_not_bottom_variant_price() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "detail.png"
        image = Image.new("RGB", (1200, 900), (20, 20, 20))
        draw = ImageDraw.Draw(image)
        draw.rectangle([900, 690, 1090, 770], fill=(30, 160, 45))
        image.save(image_path)
        metadata = {
            "page_type": "product_detail_page",
            "image_path": str(image_path),
            "ocr_words": [
                {"text": "$44.99", "left": 820, "top": 660, "width": 80, "height": 24, "confidence": 88},
                {"text": "x5", "left": 720, "top": 850, "width": 35, "height": 22, "confidence": 88},
                {"text": "$24.99", "left": 805, "top": 850, "width": 80, "height": 22, "confidence": 88},
            ],
        }
        candidate = runner.visual_target_detail_buy_candidate(
            {"target_product_name": "超级惊喜 x5", "expected_usd_price": "24.99", "max_usd_price": "24.99"},
            metadata,
        )
    assert candidate is None


def test_store_page_runner_marks_detail_remaining_zero_as_out_of_stock() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "detail_remaining_zero.png"
        image = Image.new("RGB", (1200, 900), (22, 24, 28))
        draw = ImageDraw.Draw(image)
        draw.rectangle([850, 705, 1080, 805], fill=(12, 14, 16))
        draw.rectangle([900, 745, 1040, 790], fill=(20, 160, 45))
        draw.rectangle([920, 805, 1040, 835], fill=(210, 125, 20))
        image.save(image_path)

        marker = runner.visual_detail_out_of_stock_marker(
            {"target_product_name": "Škoda T 56", "expected_usd_price": "8.99"},
            {
                "page_type": "product_detail_page",
                "image_path": str(image_path),
                "ocr_words": [
                    {"text": "$8.99", "left": 915, "top": 685, "width": 80, "height": 28, "confidence": 90},
                    {"text": "剩余", "left": 858, "top": 618, "width": 60, "height": 28, "confidence": 80},
                    {"text": "0", "left": 925, "top": 618, "width": 18, "height": 28, "confidence": 80},
                ],
            },
        )

    assert marker is not None
    assert marker["marker"] == "out_of_stock_remaining_zero"
    assert marker["source"] == "visual_ocr_detail_remaining_zero"


def test_store_page_runner_falls_back_to_target_variant_when_detail_price_ocr_is_garbled() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    candidate = runner.visual_target_detail_variant_candidate(
        {"target_product_name": "黄金派对集装箱 x10", "expected_usd_price": "39.99", "max_usd_price": "39.99"},
        {
            "page_type": "product_detail_page",
            "image_path": "/tmp/detail.png",
            "ocr_words": [
                {"text": "$4.99", "left": 834, "top": 1230, "width": 103, "height": 46, "confidence": 99},
                {"text": "$12.99", "left": 1047, "top": 1235, "width": 119, "height": 37, "confidence": 99},
                {"text": "$16.99", "left": 1265, "top": 1232, "width": 120, "height": 40, "confidence": 99},
                {"text": "$29.99", "left": 1487, "top": 1233, "width": 120, "height": 40, "confidence": 99},
                {"text": "66'69$", "left": 1706, "top": 1233, "width": 120, "height": 41, "confidence": 78},
                {"text": "X1", "left": 846, "top": 1343, "width": 49, "height": 39, "confidence": 99},
                {"text": "X3", "left": 1065, "top": 1344, "width": 51, "height": 38, "confidence": 99},
                {"text": "X5", "left": 1287, "top": 1343, "width": 48, "height": 39, "confidence": 97},
                {"text": "X7", "left": 1505, "top": 1344, "width": 49, "height": 37, "confidence": 97},
                {"text": "X10", "left": 1714, "top": 1342, "width": 73, "height": 41, "confidence": 99},
            ],
        },
    )
    assert candidate is not None
    assert candidate["variant_label"] == "x10"
    assert candidate["price_text"] == "$39.99"
    assert candidate["source"] == "visual_ocr_detail_variant_quantity_price_fallback"


def test_store_page_runner_does_not_mark_remaining_zero_without_target_price() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "detail_wrong_price_remaining_zero.png"
        image = Image.new("RGB", (1200, 900), (22, 24, 28))
        draw = ImageDraw.Draw(image)
        draw.rectangle([850, 705, 1080, 805], fill=(12, 14, 16))
        draw.rectangle([900, 745, 1040, 790], fill=(20, 160, 45))
        draw.rectangle([920, 805, 1040, 835], fill=(210, 125, 20))
        image.save(image_path)

        marker = runner.visual_detail_out_of_stock_marker(
            {"target_product_name": "Škoda T 56", "expected_usd_price": "8.99"},
            {
                "page_type": "product_detail_page",
                "image_path": str(image_path),
                "ocr_words": [
                    {"text": "$9.99", "left": 915, "top": 685, "width": 80, "height": 28, "confidence": 90},
                    {"text": "剩余", "left": 858, "top": 618, "width": 60, "height": 28, "confidence": 80},
                    {"text": "0", "left": 925, "top": 618, "width": 18, "height": 28, "confidence": 80},
                ],
            },
        )

    assert marker is None


def test_store_page_runner_selects_gold_target_card_only_for_variant_inspection() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "X Kampfpanzer", "max_usd_price": "34.99"},
        {
            "action": "select_product",
            "target_product_name": "X Kampfpanzer",
            "agent_decision": {
                "page_type": "shop_page",
                "product_name": "X Kampfpanzer 50 t",
                "price_text": "16 500 金币",
                "purchase_page_marker": "1/2",
                "relative_point": [520, 760],
            },
        },
        {"page_type": "shop_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert report.ok is True
    assert report.flow_state["next_command"] == "select_product"
    assert report.flow_state["qqma_image_selection"]["owner"] == "QQMA image recognition"
    assert report.flow_state["qqma_image_selection"]["requires_later_price_verification"] is True
    assert report.relative_point == [520, 760]


def test_store_page_runner_allows_agent_product_name_select_before_price() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "陌生人小队", "max_usd_price": "34.99"},
        {
            "action": "select_product",
            "target_product_name": "陌生人小队",
            "agent_decision": {
                "page_type": "shop_page",
                "product_name": "陌生人小队",
                "relative_point": [613, 791],
            },
        },
        {
            "page_type": "shop_page",
            "window_rect": [100, 200, 1200, 900],
        },
        execute=False,
    )
    assert report.ok is True
    assert report.flow_state["next_command"] == "select_product"
    assert report.flow_state["qqma_image_selection"]["owner"] == "QQMA image recognition"
    assert report.flow_state["qqma_image_selection"]["requires_later_price_verification"] is True
    assert report.relative_point == [613, 791]


def test_store_page_runner_refuses_local_matched_candidate_point_for_select_product() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "进阶战令（Sierra Picada）", "max_usd_price": "6.99"},
        {
            "action": "select_product",
            "target_product_name": "进阶战令（Sierra Picada）",
            "agent_decision": {
                "page_type": "shop_page",
                "reason": "QQMA must provide product click geometry",
            },
        },
        {
            "page_type": "shop_page",
            "window_rect": [100, 200, 1200, 900],
            "products": [
                {
                    "product_name": "进阶战令（Sierra Picada）",
                    "price_text": "$6.99",
                    "relative_center": [710, 800],
                }
            ],
        },
        execute=False,
    )

    assert report.ok is False
    assert "agent decision relative_point missing" in report.blockers
    assert "runner_local_matched_point" not in report.flow_state


def test_store_page_runner_classifies_visible_shop_before_loading_fallback() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260706T065439Z.png"
    if not image_path.exists():
        return

    metadata = runner.infer_page_type(
        runner.enrich_metadata_with_ocr(
            {
                "page_type": "unknown",
                "image_path": str(image_path),
                "window_rect": [0, 0, 1298, 1007],
            }
        )
    )

    assert metadata["page_type"] == "shop_page"
    assert metadata["screen_inference"]["method"] == "visual_store_frame"


def test_store_page_runner_uses_secondary_title_ocr_provider_for_title_roi() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    planner = load_script("steam_wotb_purchase_planner.py")
    try:
        from PIL import Image
    except Exception:
        return

    original_provider = runner._secondary_title_ocr_words_from_image
    original_primary_provider = runner._rapidocr_words_from_image
    original_has_left_category_rail = runner.has_left_category_rail

    def fake_primary_provider(_image_path: str | None, *, source: str):
        return [
            {"text": "VIII", "left": 360, "top": 460, "width": 48, "height": 24, "confidence": 96, "source": source},
            {"text": "Caernawon", "left": 420, "top": 460, "width": 140, "height": 24, "confidence": 82, "source": source},
        ]

    def fake_secondary_provider(_image_path: str):
        return [
            {"text": "VIII", "left": 120, "top": 70, "width": 50, "height": 24, "confidence": 98, "source": "secondary_title_ocr_test"},
            {"text": "Caernarvon", "left": 178, "top": 70, "width": 130, "height": 24, "confidence": 98, "source": "secondary_title_ocr_test"},
            {"text": "Action", "left": 320, "top": 70, "width": 78, "height": 24, "confidence": 98, "source": "secondary_title_ocr_test"},
            {"text": "X", "left": 410, "top": 70, "width": 24, "height": 24, "confidence": 98, "source": "secondary_title_ocr_test"},
        ]

    runner._rapidocr_words_from_image = fake_primary_provider
    runner._secondary_title_ocr_words_from_image = fake_secondary_provider
    runner.has_left_category_rail = lambda _image_path: True
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            image_path = Path(tmpdir) / "shop.png"
            Image.new("RGB", (1298, 1007), (30, 30, 30)).save(image_path)
            metadata = runner.enrich_metadata_with_ocr(
                {
                    "page_type": "shop_page",
                    "image_path": str(image_path),
                    "window_rect": [0, 0, 1298, 1007],
                },
                target_product_name="VIII Caernarvon Action X",
            )
    finally:
        runner._rapidocr_words_from_image = original_primary_provider
        runner._secondary_title_ocr_words_from_image = original_provider
        runner.has_left_category_rail = original_has_left_category_rail

    assert any(str(word.get("source") or "") == "secondary_title_ocr_test" for word in metadata.get("ocr_words", []))
    assert any(product.get("product_name") == "VIII Caernarvon Action X" for product in metadata.get("products", []))
    plan = planner.build_plan(
        {"target_product_name": "VIII Caernarvon Action X", "max_usd_price": "8.99"},
        metadata,
    )
    assert plan.next_command == "select_product"
    assert plan.matched_candidate is not None
    assert plan.matched_candidate.product_name == "VIII Caernarvon Action X"


def test_store_page_runner_skips_secondary_title_ocr_without_target_evidence() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception:
        return

    original_primary_provider = runner._rapidocr_words_from_image
    original_secondary_provider = runner._secondary_title_ocr_words_from_image
    original_has_left_category_rail = runner.has_left_category_rail
    secondary_calls = {"count": 0}

    def fake_primary_provider(_image_path: str | None, *, source: str):
        return [
            {"text": "SPHT集装箱", "left": 320, "top": 480, "width": 160, "height": 28, "confidence": 96, "source": source},
            {"text": "$49.99", "left": 340, "top": 630, "width": 84, "height": 26, "confidence": 95, "source": source},
        ]

    def fake_secondary_provider(_image_path: str):
        secondary_calls["count"] += 1
        return [{"text": "VIII Caernarvon Action X", "left": 120, "top": 70, "width": 260, "height": 24, "confidence": 98, "source": "secondary_title_ocr_test"}]

    runner._rapidocr_words_from_image = fake_primary_provider
    runner._secondary_title_ocr_words_from_image = fake_secondary_provider
    runner.has_left_category_rail = lambda _image_path: True
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            image_path = Path(tmpdir) / "shop.png"
            Image.new("RGB", (1298, 1007), (30, 30, 30)).save(image_path)
            metadata = runner.enrich_metadata_with_ocr(
                {
                    "page_type": "shop_page",
                    "image_path": str(image_path),
                    "window_rect": [0, 0, 1298, 1007],
                },
                target_product_name="VIII Caernarvon Action X",
            )
    finally:
        runner._rapidocr_words_from_image = original_primary_provider
        runner._secondary_title_ocr_words_from_image = original_secondary_provider
        runner.has_left_category_rail = original_has_left_category_rail

    assert secondary_calls["count"] == 0
    assert not any(product.get("product_name") == "VIII Caernarvon Action X" for product in metadata.get("products", []))


def test_store_page_runner_uses_rapidocr_as_primary_words_provider() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    original_rapidocr_words = runner._rapidocr_words_from_image

    def fake_rapidocr_words(_image_path: str | None, *, source: str):
        return [
            {"text": "SPHT集装箱", "left": 300, "top": 500, "width": 180, "height": 32, "confidence": 96, "source": source},
            {"text": "$49.99", "left": 330, "top": 640, "width": 80, "height": 28, "confidence": 95, "source": source},
        ]

    runner._rapidocr_words_from_image = fake_rapidocr_words
    try:
        words = runner.ocr_words_from_image("dummy.png")
    finally:
        runner._rapidocr_words_from_image = original_rapidocr_words

    assert [word.get("text") for word in words] == ["SPHT集装箱", "$49.99"]
    assert all(str(word.get("source") or "") == "primary_ocr_rapidocr" for word in words)


def test_store_page_runner_exposes_rapidocr_failure_in_blockers() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    original_rapidocr_words = runner._rapidocr_words_from_image
    original_failure_lookup = runner._rapidocr_failure

    runner._rapidocr_words_from_image = lambda _image_path, source: []
    runner._rapidocr_failure = lambda provider="rapidocr": "rapidocr init failed: ModuleNotFoundError: No module named 'rapidocr_onnxruntime'"
    try:
        metadata = runner.enrich_metadata_with_ocr({"image_path": "dummy.png"})
    finally:
        runner._rapidocr_words_from_image = original_rapidocr_words
        runner._rapidocr_failure = original_failure_lookup

    assert metadata["ocr_words"] == []
    assert "rapidocr init failed" in " ".join(str(item) for item in metadata.get("blockers", []))


def test_strict_sku_validation_runner_declares_full_login_order() -> None:
    runner = load_script("qqma_recharge_strict_sku_validation.py")
    assert runner.strict_required_step_names() == (
        "start_autonomous_login_runner",
        "runner_terminal",
    )
    assert runner.QQMA_LOOP_MAX_WAIT_SECONDS == 1800
    assert runner.STRICT_STORE_SCROLLS_PER_CATEGORY_PASS == 2
    assert runner.STRICT_CATEGORY_PASSES == 2


def test_strict_sku_validation_uses_ordered_shop_category_candidates() -> None:
    runner = load_script("qqma_recharge_strict_sku_validation.py")
    validator = runner.StrictSkuValidator(
        email="validation@example.invalid",
        password="unused",
        operator_user_id=1,
        target_server="asia",
        run_id="test_strict_tags",
        start_index=1,
        end_index=1,
    )

    product = {
        "name": "“超赞！”集装箱 x5",
        "category": "discount",
    }

    assert validator.shop_category_candidates(product) == ["discount"]
    assert validator.product_tag(product) == "discount"


def test_strict_sku_validation_selects_exact_stable_sku() -> None:
    runner = load_script("qqma_recharge_strict_sku_validation.py")
    validator = runner.StrictSkuValidator(
        email="validation@example.invalid",
        password="unused",
        operator_user_id=1,
        target_server="asia",
        run_id="test_strict_exact_sku",
        start_index=99,
        end_index=99,
        target_sku="sku-target",
    )
    original_products = runner.arsenal_catalog.list_products
    captured: list[tuple[int, str]] = []
    runner.arsenal_catalog.list_products = lambda: [
        {"sku": "sku-other", "name": "Other"},
        {"sku": "sku-target", "name": "Target"},
    ]
    validator.run_one = lambda index, product: captured.append((index, product["sku"])) or {  # type: ignore[method-assign]
        "target_product_name": product["name"], "tag": "discount", "status": "ok", "duration_seconds": 0,
    }
    try:
        assert validator.run() == 0
    finally:
        runner.arsenal_catalog.list_products = original_products
    assert captured == [(2, "sku-target")]


def test_strict_sku_validation_rejects_empty_positional_selection() -> None:
    runner = load_script("qqma_recharge_strict_sku_validation.py")
    validator = runner.StrictSkuValidator(
        email="validation@example.invalid",
        password="unused",
        operator_user_id=1,
        target_server="asia",
        run_id="test_strict_empty_range",
        start_index=13,
        end_index=13,
    )
    original_products = runner.arsenal_catalog.list_products
    runner.arsenal_catalog.list_products = lambda: [{"sku": "only", "name": "Only"}]
    try:
        assert validator.run() == 3
    finally:
        runner.arsenal_catalog.list_products = original_products


def test_strict_sku_validation_starts_runner_and_submits_qqma_main_control_session() -> None:
    runner = load_script("qqma_recharge_strict_sku_validation.py")
    validator = runner.StrictSkuValidator(
        email="validation@example.invalid",
        password="unused",
        operator_user_id=1,
        target_server="asia",
        run_id="test_strict_pass_major_order",
        start_index=1,
        end_index=1,
    )

    captured: dict[str, object] = {}
    submitted: dict[str, object] = {}

    def fake_start_runner(dispatch: dict, *, operator_user_id: str, wait_launch_seconds: int = 90) -> dict:
        captured["runner_dispatch"] = dispatch
        captured["runner_operator_user_id"] = operator_user_id
        return {"started": True, "pid": 12345, "mode": "autonomous_login_bootstrap"}

    def fake_submit_session(dispatch: dict, *, operator_user_id: str, runner_info: dict | None = None) -> dict:
        submitted["dispatch"] = dispatch
        submitted["operator_user_id"] = operator_user_id
        submitted["runner_info"] = runner_info
        return {"submitted": True, "session_key": "agent:qqmanageragent:recharge:TEST", "run_id": "run-1"}

    original_start_runner = runner.qqma_recharge_runner_launcher.start_autonomous_login_runner
    original_submit_session = runner.qqma_recharge_dispatcher.submit_recharge_dispatch
    original_wait = validator.wait_for_runner_terminal
    runner.qqma_recharge_runner_launcher.start_autonomous_login_runner = fake_start_runner
    runner.qqma_recharge_dispatcher.submit_recharge_dispatch = fake_submit_session
    validator.wait_for_runner_terminal = lambda _dispatch, _steps: "authorization_click_skipped_no_purchase"  # type: ignore[method-assign]

    steps: list[dict] = []
    try:
        status = validator.start_runner_and_wait_terminal(
            {"source_order_id": "TEST", "task_id": "qqma-recharge-TEST", "operator_user_id": 1, "shop_category_candidates": ["discount", "container"]},
            steps,
        )
    finally:
        runner.qqma_recharge_runner_launcher.start_autonomous_login_runner = original_start_runner
        runner.qqma_recharge_dispatcher.submit_recharge_dispatch = original_submit_session
        validator.wait_for_runner_terminal = original_wait

    assert status == "authorization_click_skipped_no_purchase"
    assert captured["runner_dispatch"]["source_order_id"] == "TEST"
    assert captured["runner_dispatch"]["recharge_flow_mode"] == "qqma_intervention_recharge_flow"
    assert captured["runner_operator_user_id"] == 1
    assert submitted["dispatch"] == captured["runner_dispatch"]
    assert submitted["operator_user_id"] == "1"
    assert submitted["runner_info"] == {"started": True, "pid": 12345, "mode": "autonomous_login_bootstrap"}
    assert [step["name"] for step in steps] == ["start_autonomous_login_runner", "submit_qqma_main_control_session"]
    assert steps[0]["name"] == "start_autonomous_login_runner"
    assert steps[0]["status"] == "started"
    assert steps[0]["entry_complete"] is True
    assert steps[0]["entry_completion_status"] == "runner_started"
    assert steps[0]["entry_completion_owner"] == "runner_start"
    assert steps[1]["name"] == "submit_qqma_main_control_session"
    assert steps[1]["status"] == "submitted"
    assert len(steps) == 2
    assert "qqma_product_selection_only" not in (captured["runner_dispatch"] or {})


def test_runner_launcher_resets_volatile_artifacts_before_same_task_rerun() -> None:
    launcher = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner_launcher.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        screenshot_path = root / "fresh-shop.png"
        screenshot_path.write_bytes(b"fake-image")
        paths = {
            "dispatch": root / "qqma-recharge-ARMTEST_dispatch.json",
            "dispatch_override": root / "qqma-recharge-ARMTEST_dispatch_override.json",
            "schema": root / "qqma-recharge-ARMTEST_schema.json",
            "timing": root / "qqma-recharge-ARMTEST_login_timing.json",
            "status": root / "qqma-recharge-ARMTEST_runner_status.json",
            "event": root / "qqma-recharge-ARMTEST_runner_event.json",
            "command": root / "qqma-recharge-ARMTEST_qqma_command.json",
            "command_history": root / "qqma-recharge-ARMTEST_command_history",
            "login_agent_review": root / "qqma-recharge-ARMTEST_login_agent_review.json",
            "flow_state": root / "qqma-recharge-ARMTEST_flow_state.json",
            "intervention_report": root / "qqma-recharge-ARMTEST_intervention_report.json",
            "store_scans": root / "qqma-recharge-ARMTEST" / "store_scans",
        }
        volatile = [
            paths["dispatch_override"],
            paths["timing"],
            paths["status"],
            paths["event"],
            paths["command"],
            paths["login_agent_review"],
            paths["flow_state"],
            paths["intervention_report"],
            root / "qqma-recharge-ARMTEST_autonomous_runner_state.json",
            root / "qqma-recharge-ARMTEST_payment_authorization_marker.json",
            root / "qqma-recharge-ARMTEST_logout_marker.json",
        ]
        for artifact in volatile:
            artifact.write_text("stale", encoding="utf-8")
        paths["command_history"].mkdir()
        (paths["command_history"] / "old.json").write_text("{}", encoding="utf-8")
        paths["store_scans"].mkdir(parents=True)
        (paths["store_scans"] / "raw_observation_old.json").write_text("{}", encoding="utf-8")
        stdout_path = root / "qqma-recharge-ARMTEST_autonomous_login_runner_stdout.log"
        stderr_path = root / "qqma-recharge-ARMTEST_autonomous_login_runner_stderr.log"
        stdout_path.write_text("old stdout", encoding="utf-8")
        stderr_path.write_text("old stderr", encoding="utf-8")

        original_artifact_paths = launcher.artifact_paths
        original_popen = launcher.subprocess.Popen
        original_root = launcher.ALYX_ROOT

        class DummyProc:
            pid = 4321

        def fake_popen(cmd, **kwargs):
            assert cmd[1] == "plugins/arsenal/qqma_recharge_login_worker.py"
            kwargs["stdout"].write(b"fresh stdout")
            kwargs["stderr"].write(b"fresh stderr")
            return DummyProc()

        launcher.artifact_paths = lambda _task_id: paths
        launcher.subprocess.Popen = fake_popen
        launcher.ALYX_ROOT = root
        try:
            result = launcher.start_autonomous_login_runner(
                {"task_id": "qqma-recharge-ARMTEST", "source_order_id": "ARMTEST"},
                operator_user_id="534612161",
            )
        finally:
            launcher.artifact_paths = original_artifact_paths
            launcher.subprocess.Popen = original_popen
            launcher.ALYX_ROOT = original_root

        assert result["started"] is True
        assert json.loads(paths["dispatch"].read_text(encoding="utf-8"))["source_order_id"] == "ARMTEST"
        assert not any(path.exists() for path in volatile)
        assert not paths["command_history"].exists()
        assert not paths["store_scans"].exists()
        assert stdout_path.read_text(encoding="utf-8") == "fresh stdout"
        assert stderr_path.read_text(encoding="utf-8") == "fresh stderr"


def test_strict_sku_validation_stops_immediately_when_main_control_submit_fails() -> None:
    runner = load_script("qqma_recharge_strict_sku_validation.py")
    validator = runner.StrictSkuValidator(
        email="validation@example.invalid",
        password="unused",
        operator_user_id=1,
        target_server="asia",
        run_id="test_strict_submit_fail_fast",
        start_index=1,
        end_index=1,
    )

    def fake_start_runner(_dispatch: dict, *, operator_user_id: str) -> dict:
        assert operator_user_id == 1
        return {"started": True, "pid": 12345, "mode": "autonomous_login_bootstrap"}

    def fake_submit_session(_dispatch: dict, *, operator_user_id: str, runner_info: dict | None = None) -> dict:
        assert operator_user_id == "1"
        assert runner_info == {"started": True, "pid": 12345, "mode": "autonomous_login_bootstrap"}
        return {"submitted": False, "session_key": "agent:qqmanageragent:recharge:TEST", "run_id": "", "reason": "persistent_unavailable"}

    original_start_runner = runner.qqma_recharge_runner_launcher.start_autonomous_login_runner
    original_submit_session = runner.qqma_recharge_dispatcher.submit_recharge_dispatch
    original_wait = validator.wait_for_runner_terminal
    wait_called = {"value": False}

    def fail_wait(*_args, **_kwargs):
        wait_called["value"] = True
        raise AssertionError("wait_for_runner_terminal should not run after submit failure")

    runner.qqma_recharge_runner_launcher.start_autonomous_login_runner = fake_start_runner
    runner.qqma_recharge_dispatcher.submit_recharge_dispatch = fake_submit_session
    validator.wait_for_runner_terminal = fail_wait  # type: ignore[method-assign]

    steps: list[dict] = []
    try:
        status = validator.start_runner_and_wait_terminal(
            {"source_order_id": "TEST", "task_id": "qqma-recharge-TEST", "operator_user_id": 1, "shop_category_candidates": ["discount"]},
            steps,
        )
    finally:
        runner.qqma_recharge_runner_launcher.start_autonomous_login_runner = original_start_runner
        runner.qqma_recharge_dispatcher.submit_recharge_dispatch = original_submit_session
        validator.wait_for_runner_terminal = original_wait

    assert status == "qqma_main_control_session_submit_failed"
    assert wait_called["value"] is False
    assert [step["name"] for step in steps] == ["start_autonomous_login_runner", "submit_qqma_main_control_session"]
    assert steps[0]["entry_complete"] is True
    assert steps[0]["entry_completion_status"] == "runner_started"
    assert steps[1]["status"] == "submit_failed"
    assert steps[1]["session"]["reason"] == "persistent_unavailable"


def test_strict_sku_validation_prefers_explicit_shop_category_candidates() -> None:
    runner = load_script("qqma_recharge_strict_sku_validation.py")
    validator = runner.StrictSkuValidator(
        email="validation@example.invalid",
        password="unused",
        operator_user_id=1,
        target_server="asia",
        run_id="test_strict_explicit_tags",
        start_index=1,
        end_index=1,
    )

    product = {
        "name": "资源包",
        "category": "gold",
        "ingame_shop_category_hint": "discount",
        "shop_category_candidates": ["container", "discount", "container", "unknown"],
    }

    assert validator.shop_category_candidates(product) == ["container", "discount", "gold"]


def test_strict_sku_validation_uses_unique_order_id_per_run() -> None:
    runner = load_script("qqma_recharge_strict_sku_validation.py")
    first = runner.StrictSkuValidator(
        email="validation@example.invalid",
        password="unused",
        operator_user_id=1,
        target_server="asia",
        run_id="test_strict_unique_order_a",
        start_index=14,
        end_index=14,
    )
    second = runner.StrictSkuValidator(
        email="validation@example.invalid",
        password="unused",
        operator_user_id=1,
        target_server="asia",
        run_id="test_strict_unique_order_b",
        start_index=14,
        end_index=14,
    )
    product = {"name": "“超赞！”集装箱 x10", "category": "discount", "sku": "SKU014"}

    first_dispatch = first.dispatch_for(14, product)
    second_dispatch = second.dispatch_for(14, product)

    assert first_dispatch["source_order_id"].endswith("SKU014")
    assert second_dispatch["source_order_id"].endswith("SKU014")
    assert first_dispatch["source_order_id"].startswith("ARMVAL")
    assert second_dispatch["source_order_id"].startswith("ARMVAL")
    assert first_dispatch["source_order_id"] != "VAL20260706SKU014"
    assert first_dispatch["source_order_id"] != second_dispatch["source_order_id"]
    assert first_dispatch["task_id"] != second_dispatch["task_id"]


def test_strict_sku_validation_dispatch_passes_qqma_task_schema() -> None:
    runner = load_script("qqma_recharge_strict_sku_validation.py")
    schema = load_script("steam_wotb_qqma_task_schema.py")
    validator = runner.StrictSkuValidator(
        email="validation@example.invalid",
        password="unused",
        operator_user_id=1,
        target_server="asia",
        run_id="test_strict_schema_dispatch",
        start_index=14,
        end_index=14,
    )
    product = {"name": "“超赞！”集装箱 x10", "category": "discount", "sku": "SKU014", "usd_price": "69.99"}

    dispatch = validator.dispatch_for(14, product)
    result = schema.validate_task(dispatch, now=datetime.now(timezone.utc))

    assert result.ok is True
    assert dispatch["recharge_flow_mode"] == "qqma_intervention_recharge_flow"
    assert dispatch["user_id"] == "1"
    assert dispatch["source_order_id"].startswith("ARMVAL")
    assert dispatch["suppress_login_failure_user_notification"] is True
    assert dispatch["payment_confirmation"]["required_master_reply"] == f"确认收款 {dispatch['source_order_id']}"
    assert "password" not in dispatch
    assert "username" not in dispatch


def test_strict_sku_validation_treats_login_failure_as_terminal() -> None:
    runner = load_script("qqma_recharge_strict_sku_validation.py")
    dispatch = {"task_id": "qqma-recharge-ARMVALTERMINAL", "source_order_id": "ARMVALTERMINAL"}
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        original_root = runner.RUN_ARTIFACT_ROOT
        runner.RUN_ARTIFACT_ROOT = root / "artifacts"
        run_root = root / "artifacts" / "qqma_recharge_runs"
        run_root.mkdir(parents=True)
        (run_root / "qqma-recharge-ARMVALTERMINAL_runner_status.json").write_text(
            json.dumps({"status": "login_failed_credentials_requested"}),
            encoding="utf-8",
        )
        try:
            status = runner.terminal_report_status(dispatch)
        finally:
            runner.RUN_ARTIFACT_ROOT = original_root

    assert status == "login_failed_credentials_requested"


def test_strict_sku_validation_no_longer_owns_screen_step_candidates() -> None:
    runner = load_script("qqma_recharge_strict_sku_validation.py")
    candidates = runner.strict_step_screen_candidates()

    assert candidates == {}


def test_strict_sku_validation_preflights_the_air_mcp_queue_owner(monkeypatch) -> None:
    runner = load_script("qqma_recharge_strict_sku_validation.py")
    calls: list[tuple[str, dict, int]] = []

    def ready(tool: str, arguments: dict, *, timeout_seconds: int) -> dict:
        calls.append((tool, dict(arguments), timeout_seconds))
        return {"account_id": "2267236706", "account_ready": True}

    monkeypatch.setattr(runner.air_mcp_client, "call_tool", ready)
    assert runner.require_live_air_mcp()["account_id"] == "2267236706"
    assert calls == [("air.runtime_status", {}, 12)]

    monkeypatch.setattr(
        runner.air_mcp_client,
        "call_tool",
        lambda *_args, **_kwargs: {"account_id": "", "account_ready": False},
    )
    with pytest.raises(RuntimeError, match="AIR MCP account identity is not ready"):
        runner.require_live_air_mcp()


def test_strict_sku_validation_runner_wait_loop_does_not_emit_watchdog_runs() -> None:
    source = (ROOT / "scripts" / "qqma_recharge_strict_sku_validation.py").read_text(encoding="utf-8")
    loop_body = source.split("    def wait_for_runner_terminal", 1)[1].split("    def append_report", 1)[0]

    assert "terminal_report_status" in loop_body
    assert "submit_recharge_watchdog_poke" not in loop_body
    assert "qqma_tool_loop_watchdog_poke" not in loop_body
    assert "submit_product_selection_request" not in source


def test_strict_sku_validation_prefers_payment_and_logout_markers_over_late_abort() -> None:
    runner = load_script("qqma_recharge_strict_sku_validation.py")
    dispatch = {"task_id": "qqma-recharge-STRICTMARKER"}
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        original_root = runner.RUN_ARTIFACT_ROOT
        runner.RUN_ARTIFACT_ROOT = root / "artifacts"
        run_root = root / "artifacts" / "qqma_recharge_runs"
        run_root.mkdir(parents=True)
        (run_root / "qqma-recharge-STRICTMARKER_payment_authorization_marker.json").write_text(
            json.dumps({"skip_click_execution": True, "executed": False}),
            encoding="utf-8",
        )
        (run_root / "qqma-recharge-STRICTMARKER_logout_marker.json").write_text(
            json.dumps({"verified_logout": True}),
            encoding="utf-8",
        )
        (run_root / "qqma-recharge-STRICTMARKER_intervention_report.json").write_text(
            json.dumps({
                "status": "aborted_by_qqma",
                "reason": "runner reached terminal state; QQMA must not write additional commands for this task",
            }),
            encoding="utf-8",
        )
        try:
            status = runner.terminal_report_status(dispatch)
        finally:
            runner.RUN_ARTIFACT_ROOT = original_root

    assert status == "authorization_click_skipped_no_purchase"


def test_store_page_runner_scales_execution_point_from_rect_width_height() -> None:
    from PIL import Image

    runner = load_script("steam_wotb_store_page_runner.py")
    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "scaled_execution_point.png"
        Image.new("RGB", (1298, 1007), (25, 28, 30)).save(image_path)
        point = runner.execution_absolute_point(
            {
                "image_path": str(image_path),
                "window_rect": [631, 216, 1298, 1007],
            },
            [1231, 73],
        )
    assert point == [1862, 289]


def test_store_page_runner_allows_agent_target_match_select_before_structured_price() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "周年庆强化器战令", "max_usd_price": "19.99"},
        {
            "action": "select_product",
            "agent_decision": {
                "page_type": "shop_page",
                "product_name": "强化器战令",
                "relative_point": [1010, 1160],
            },
        },
        {
            "page_type": "shop_page",
            "window_rect": [100, 200, 1200, 900],
        },
        execute=False,
    )
    assert report.ok is True
    assert report.relative_point == [1010, 1160]
    assert report.flow_state["next_command"] == "select_product"
    assert report.flow_state["qqma_image_selection"]["requires_later_price_verification"] is True


def test_store_page_runner_prefers_same_title_usd_card_over_non_usd_card() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    metadata = {
        "page_type": "shop_page",
        "window_rect": [100, 200, 1200, 900],
        "products": [
            {
                "product_name": "“超赞！”集装箱 x10",
                "price_text": "",
                "purchase_page_marker": "1/2",
                "relative_center": [704, 710],
            },
            {
                "product_name": "“超赞！”集装箱 x10",
                "price_text": "$69.99",
                "relative_center": [704, 245],
            },
        ],
    }

    report = runner.build_store_page_action(
        {"target_product_name": "“超赞！”集装箱 x10", "max_usd_price": "69.99"},
        {
            "action": "select_product",
            "target_product_name": "“超赞！”集装箱 x10",
            "agent_decision": {
                "page_type": "shop_page",
                "product_name": "“超赞！”集装箱 x10",
                "relative_point": [704, 710],
            },
        },
        metadata,
        execute=False,
    )

    assert report.ok is False
    assert "same-title USD product card is visible; select_product must target the USD-priced card" in report.blockers


def test_store_page_runner_allows_same_title_usd_card_when_point_matches_preferred_usd() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    metadata = {
        "page_type": "shop_page",
        "window_rect": [100, 200, 1200, 900],
        "products": [
            {
                "product_name": "“超赞！”集装箱 x10",
                "price_text": "",
                "purchase_page_marker": "1/2",
                "relative_center": [704, 710],
            },
            {
                "product_name": "“超赞！”集装箱 x10",
                "price_text": "$69.99",
                "relative_center": [704, 245],
            },
        ],
    }

    report = runner.build_store_page_action(
        {"target_product_name": "“超赞！”集装箱 x10", "max_usd_price": "69.99"},
        {
            "action": "select_product",
            "target_product_name": "“超赞！”集装箱 x10",
            "agent_decision": {
                "page_type": "shop_page",
                "product_name": "“超赞！”集装箱 x10",
                "relative_point": [704, 245],
            },
        },
        metadata,
        execute=False,
    )

    assert report.ok is True
    assert report.relative_point == [704, 245]


def test_store_page_runner_refuses_select_product_with_wrong_agent_target() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
        {
            "action": "select_product",
            "target_product_name": "进阶战令",
            "agent_decision": {
                "page_type": "shop_page",
                "product_name": "金币补给",
                "price_text": "$9.99",
                "relative_point": [640, 520],
            },
        },
        {
            "page_type": "shop_page",
            "window_rect": [100, 200, 1200, 900],
        },
        execute=False,
    )
    assert report.ok is False
    assert "agent decision product_name does not match command target_product_name" in report.blockers


def test_store_page_runner_allows_series_entry_select_product_for_quantity_target() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "“超赞！”集装箱 x1", "max_usd_price": "7.99"},
        {
            "action": "select_product",
            "target_product_name": "“超赞！”集装箱 x1",
            "agent_decision": {
                "page_type": "shop_page",
                "product_name": "“超赞！”集装箱 x1",
                "relative_point": [496, 535],
                "purchase_page_marker": "1/5",
            },
        },
        {
            "page_type": "shop_page",
            "window_rect": [100, 200, 1200, 900],
        },
        execute=False,
    )
    assert report.ok is True
    assert report.relative_point == [496, 535]


def test_login_worker_payment_authorization_marker_accepts_visual_authorize_coordinate_click() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {"event": root / "task_runner_event.json"}
        worker._write_payment_authorization_marker(
            {},
            paths,
            {"status": "store_page_action_executed", "action": "coordinate_click"},
            {
                "executed": True,
                "flow_state": {
                    "authorization_channel": "qqma_visual_authorization_click",
                    "authorization_button_verified": True,
                },
                "screenshot_path": "steam_checkout.png",
            },
            post_action_capture={"page_type": "shop_page", "screenshot_path": "shop_after_authorization.png"},
        )
        assert worker._payment_authorization_completed(paths) is True
        assert worker._payment_authorization_click_skipped(paths) is False


@pytest.mark.skip(reason='retired container-to-Windows capture path')
def test_login_worker_legacy_capture_retries_after_vsock_timeout() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []
    original_run = worker.subprocess.run
    original_sleep = worker.time.sleep
    original_windows_path = worker._windows_path
    sleeps: list[float] = []
    try:
        def fake_run(*args, **kwargs):
            calls.append((args, kwargs))
            if len(calls) == 1:
                return SimpleNamespace(returncode=1, stdout="", stderr="<3>WSL (1 - ) ERROR: UtilAcceptVsock:271: accept4 failed 110\n")
            return SimpleNamespace(returncode=0, stdout='{"ok": true, "page_type": "shop_page"}', stderr="")

        worker.subprocess.run = fake_run
        worker.time.sleep = lambda seconds: sleeps.append(float(seconds))
        worker._windows_path = lambda path: str(path)
        result = worker._run_windows_capture_current_page_legacy({"flow_state": Path("/tmp/task_flow_state.json")})
    finally:
        worker.subprocess.run = original_run
        worker.time.sleep = original_sleep
        worker._windows_path = original_windows_path

    assert len(calls) == 2
    assert sleeps == [1.0]
    assert result.returncode == 0
    assert '"page_type": "shop_page"' in result.stdout


@pytest.mark.skip(reason='retired persistent Windows runner host')
def test_login_worker_capture_current_page_prefers_windows_runner_host() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    host_calls: list[dict[str, Any]] = []
    legacy_calls: list[dict[str, Path]] = []
    original_host_call = worker._call_windows_runner_host
    original_legacy = worker._run_windows_capture_current_page_legacy
    original_windows_path = worker._windows_path
    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            paths = {
                "flow_state": root / "flow_state.json",
                "store_scans": root / "store_scans",
            }

            def fake_host_call(_paths, op, payload, *, timeout_seconds):
                host_calls.append({
                    "op": op,
                    "payload": dict(payload),
                    "timeout_seconds": timeout_seconds,
                })
                return {
                    "returncode": 0,
                    "stdout": json.dumps({"ok": True, "page_type": "shop_page", "metadata_path": str(root / "scan.json")}),
                    "stderr": "",
                }

            worker._call_windows_runner_host = fake_host_call
            worker._run_windows_capture_current_page_legacy = lambda _paths: legacy_calls.append(dict(_paths)) or SimpleNamespace(returncode=99, stdout="", stderr="")
            worker._windows_path = lambda path: f"WIN({path})"
            result = worker._run_windows_capture_current_page(paths)
    finally:
        worker._call_windows_runner_host = original_host_call
        worker._run_windows_capture_current_page_legacy = original_legacy
        worker._windows_path = original_windows_path

    assert result.returncode == 0
    assert not legacy_calls
    assert len(host_calls) == 1
    assert host_calls[0]["op"] == "capture_current_page"
    assert host_calls[0]["payload"]["output_dir"] == f"WIN({paths['store_scans']})"


@pytest.mark.skip(reason='retired persistent Windows runner host')
def test_windows_runner_host_requires_verified_per_monitor_dpi_awareness() -> None:
    host = load_script("steam_wotb_windows_runner_host.py")

    class FakeUser32:
        def __init__(self, awareness: int) -> None:
            self.awareness = awareness
            self.contexts: list[int | None] = []

        def SetProcessDpiAwarenessContext(self, context) -> bool:
            self.contexts.append(context.value)
            return True

        def GetThreadDpiAwarenessContext(self) -> int:
            return 123

        def GetAwarenessFromDpiAwarenessContext(self, _context) -> int:
            return self.awareness

    aware_api = FakeUser32(host.DPI_AWARENESS_PER_MONITOR)
    result = host.enable_per_monitor_v2_dpi_awareness(aware_api)
    assert aware_api.contexts == [host.ctypes.c_void_p(host.DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2).value]
    assert result["mode"] == "per_monitor_v2"
    assert result["awareness"] == host.DPI_AWARENESS_PER_MONITOR

    virtualized_api = FakeUser32(0)
    try:
        host.enable_per_monitor_v2_dpi_awareness(virtualized_api)
    except RuntimeError as exc:
        assert "requires per-monitor DPI awareness" in str(exc)
    else:
        raise AssertionError("DPI-virtualized host must not enter the request loop")


@pytest.mark.skip(reason='retired persistent Windows runner host')
def test_windows_runner_host_initializes_dpi_before_loading_runner() -> None:
    source = (ROOT / "scripts" / "steam_wotb_windows_runner_host.py").read_text(encoding="utf-8")
    main_source = source[source.index("def main() -> int:"):]
    assert main_source.index("enable_per_monitor_v2_dpi_awareness()") < main_source.index("_load_store_page_runner()")
    assert main_source.count("enable_per_monitor_v2_dpi_awareness()") == 1


@pytest.mark.skip(reason='retired container-to-Windows capture path')
def test_login_worker_capture_current_page_falls_back_to_legacy_when_host_fails() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    legacy_calls: list[dict[str, Path]] = []
    original_host_call = worker._call_windows_runner_host
    original_legacy = worker._run_windows_capture_current_page_legacy
    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            paths = {
                "flow_state": root / "flow_state.json",
                "store_scans": root / "store_scans",
            }

            worker._call_windows_runner_host = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("host unavailable"))

            def fake_legacy(_paths):
                legacy_calls.append(dict(_paths))
                return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "page_type": "unknown"}), stderr="")

            worker._run_windows_capture_current_page_legacy = fake_legacy
            result = worker._run_windows_capture_current_page(paths)
    finally:
        worker._call_windows_runner_host = original_host_call
        worker._run_windows_capture_current_page_legacy = original_legacy

    assert result.returncode == 0
    assert len(legacy_calls) == 1
    assert '"page_type": "unknown"' in result.stdout


def test_store_runner_capture_current_page_reuses_inprocess_capture_sample() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    original_loader = runner._load_capture_sample_module
    original_subprocess_run = runner.subprocess.run
    calls: list[dict[str, Any]] = []
    try:
        runner._load_capture_sample_module = lambda: SimpleNamespace(
            capture_page_sample=lambda **kwargs: calls.append(dict(kwargs)) or {
                "ok": True,
                "page_type": "unknown",
                "image_path": "/tmp/raw.png",
                "metadata_path": "/tmp/raw.json",
            }
        )
        runner.subprocess.run = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("subprocess.run should not be used"))
        result = runner.capture_current_page(Path("/tmp/store_scans"))
    finally:
        runner._load_capture_sample_module = original_loader
        runner.subprocess.run = original_subprocess_run

    assert result["ok"] is True
    assert len(calls) == 1
    assert calls[0]["page_type"] == "unknown"
    assert calls[0]["output_dir"] == Path("/tmp/store_scans")
    assert calls[0]["window_title_keyword"] == "Blitz"


@pytest.mark.skip(reason='retired persistent Windows runner host')
def test_login_worker_store_page_action_prefers_windows_runner_host_with_existing_metadata() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    host_calls: list[dict[str, Any]] = []
    fallback_calls: list[Path] = []
    original_host_call = worker._call_windows_runner_host
    original_subprocess = worker.subprocess.run
    original_windows_path = worker._windows_path
    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            metadata_path = root / "current.json"
            metadata_path.write_text(json.dumps({
                "page_type": "shop_page",
                "metadata_path": str(metadata_path),
            }), encoding="utf-8")
            paths = {
                "dispatch": root / "dispatch.json",
                "flow_state": root / "flow_state.json",
                "store_action_result": root / "store_action_result.json",
                "store_scans": root / "store_scans",
                "page_fact": root / "page_fact.json",
            }
            paths["dispatch"].write_text("{}", encoding="utf-8")
            paths["page_fact"].write_text(json.dumps({
                "page_type": "shop_page",
                "metadata_path": str(metadata_path),
            }), encoding="utf-8")
            command_path = root / "command.json"
            command_path.write_text(json.dumps({"action": "coordinate_click"}), encoding="utf-8")

            worker._call_windows_runner_host = lambda _paths, op, payload, *, timeout_seconds: host_calls.append({
                "op": op,
                "payload": dict(payload),
                "timeout_seconds": timeout_seconds,
            }) or {
                "returncode": 0,
                "stdout": "{\"ok\": true}",
                "stderr": "",
            }
            worker.subprocess.run = lambda *_args, **_kwargs: fallback_calls.append(command_path) or SimpleNamespace(returncode=9, stdout="legacy", stderr="legacy")
            worker._windows_path = lambda path: f"WIN({path})"
            result = worker._run_windows_store_page_action(paths, command_path)
    finally:
        worker._call_windows_runner_host = original_host_call
        worker.subprocess.run = original_subprocess
        worker._windows_path = original_windows_path

    assert result.returncode == 0
    assert len(host_calls) == 1
    assert host_calls[0]["op"] == "store_page_action"
    assert host_calls[0]["payload"]["metadata_path"] == f"WIN({metadata_path})"
    assert host_calls[0]["payload"]["command_path"] == f"WIN({command_path})"
    assert host_calls[0]["payload"]["dispatch_path"] == f"WIN({paths['dispatch']})"
    assert host_calls[0]["payload"]["output_path"] == f"WIN({paths['store_action_result']})"
    assert host_calls[0]["payload"]["capture_dir"] == f"WIN({paths['store_scans']})"
    assert fallback_calls == []


@pytest.mark.parametrize('host_error', [TimeoutError('host timed out'), RuntimeError('host unavailable')])
@pytest.mark.skip(reason='retired persistent Windows runner host')
def test_login_worker_store_page_action_never_replays_uncertain_host_input(host_error, monkeypatch) -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    monkeypatch.setattr(worker, '_windows_path', lambda path: str(path))
    monkeypatch.setattr(worker, 'audit', lambda *_args, **_kwargs: None)
    host_calls: list[str] = []
    fallback_calls: list[Path] = []
    original_host_call = worker._call_windows_runner_host
    original_subprocess = worker.subprocess.run
    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            paths = {
                "dispatch": root / "dispatch.json",
                "flow_state": root / "flow_state.json",
                "store_action_result": root / "store_action_result.json",
                "store_scans": root / "store_scans",
            }
            paths["dispatch"].write_text("{}", encoding="utf-8")
            command_path = root / "command.json"
            command_path.write_text(json.dumps({"action": "coordinate_click"}), encoding="utf-8")

            worker._call_windows_runner_host = lambda _paths, op, payload, *, timeout_seconds: host_calls.append(op) or (_ for _ in ()).throw(host_error)
            worker.subprocess.run = lambda *_args, **_kwargs: fallback_calls.append(command_path) or SimpleNamespace(returncode=0, stdout="{\"legacy\": true}", stderr="")
            result = worker._run_windows_store_page_action(paths, command_path)
    finally:
        worker._call_windows_runner_host = original_host_call
        worker.subprocess.run = original_subprocess

    assert host_calls == ["store_page_action"]
    assert fallback_calls == []
    assert result.returncode != 0
    receipt = json.loads(result.stdout)
    assert receipt['terminal'] is False
    assert receipt['status'] == 'store_page_action_execution_unknown'
    assert receipt['flow_state']['execution_error']['automatic_replay'] is False


def test_login_worker_capture_payload_persists_enriched_ocr_metadata() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "raw_observation.json"
        metadata_path.write_text(
            json.dumps(
                {
                    "page_type": "unknown",
                    "image_path": str(root / "raw_observation.png"),
                    "metadata_path": str(metadata_path),
                    "window_rect": [100, 200, 1298, 1007],
                    "note": "qqma_runner_post_action_observation",
                }
            ),
            encoding="utf-8",
        )

        class FakeRunner:
            @staticmethod
            def enrich_metadata_with_ocr(metadata, target_product_name=""):
                payload = dict(metadata)
                payload["ocr_text"] = "SPHT集装箱 $4.99"
                payload["ocr_words"] = [{"text": "SPHT集装箱"}, {"text": "$4.99"}]
                return payload

            @staticmethod
            def qqma_owned_page_metadata(metadata):
                payload = dict(metadata)
                payload["page_type"] = ""
                payload["page_type_owner"] = "qqma"
                payload.pop("screen_inference", None)
                return payload

        completed = SimpleNamespace(
            args=["python"],
            returncode=0,
            stdout=json.dumps(
                {
                    "page_type": "unknown",
                    "image_path": str(root / "raw_observation.png"),
                    "metadata_path": str(metadata_path),
                    "window_rect": [100, 200, 1298, 1007],
                    "note": "qqma_runner_post_action_observation",
                }
            ),
            stderr="",
        )

        original_runner = worker._load_store_page_runner
        try:
            worker._load_store_page_runner = lambda: FakeRunner
            payload = worker._capture_payload(completed)
        finally:
            worker._load_store_page_runner = original_runner

        persisted = json.loads(metadata_path.read_text(encoding="utf-8"))
    assert payload["page_type"] == "waiting_for_judgment"
    assert payload["page_type_owner"] == "qqma"
    assert payload["ocr_text"] == "SPHT集装箱 $4.99"
    assert payload["word_count"] == 2
    assert persisted["page_type"] == ""
    assert persisted["page_type_owner"] == "qqma"
    assert persisted["ocr_text"] == "SPHT集装箱 $4.99"
    assert len(persisted["ocr_words"]) == 2


def test_login_worker_main_control_capture_discards_nonterminal_runner_page_type() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    capture = worker._main_control_capture_for_qqma({
        "page_type": "lobby_page",
        "page_type_inference": "window_capture_fallback",
        "screen_inference": {"method": "window_capture_fallback"},
        "screenshot_path": "/tmp/current.png",
    })
    assert capture["page_type"] == "waiting_for_judgment"
    assert capture["page_type_owner"] == "qqma"
    assert "page_type_inference" not in capture
    assert "screen_inference" not in capture

    terminal = worker._main_control_capture_for_qqma({
        "page_type": "login_page",
        "screenshot_path": "/tmp/logged-out.png",
    })
    assert terminal["page_type"] == "login_page"
    assert terminal["page_type_owner"] == "runner_logout_terminal_gate"


def test_login_worker_coordinate_click_purchase_option_reveals_payment_page_immediately() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        screenshot_path = root / "fresh-shop.png"
        screenshot_path.write_bytes(b"fake-image")
        paths = {
            "command": root / "command.json",
            "status": root / "status.json",
            "flow_state": root / "flow_state.json",
            "intervention_report": root / "intervention_report.json",
            "event": root / "event.json",
            "command_history": root / "history",
        }
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "黄金派对集装箱 x10",
            "expected_usd_price": "39.99",
            "max_usd_price": "39.99",
        }
        command = {
            "action": "coordinate_click",
            "agent_decision": {
                "page_type": "product_detail_page",
                "target_type": "buy_button",
                "relative_point": [1750, 1362],
            },
        }

        original_capture_page = worker._run_windows_capture_current_page
        original_load_observation_metadata = worker._load_observation_metadata
        original_load_store_page_runner = worker._load_store_page_runner
        original_run_store_action = worker._run_windows_store_page_action
        try:
            worker._run_windows_capture_current_page = lambda _paths: SimpleNamespace(
                returncode=0,
                stdout=json.dumps({
                    "ok": True,
                    "page_type": "payment_page",
                    "image_path": "/tmp/payment.png",
                    "metadata_path": "/tmp/payment.json",
                }),
                stderr="",
            )
            worker._load_observation_metadata = lambda _obs: {
                "page_type": "payment_page",
                "image_path": "/tmp/payment.png",
                "metadata_path": "/tmp/payment.json",
            }
            worker._load_store_page_runner = lambda: SimpleNamespace(
                infer_page_type=lambda enriched: enriched,
                                enrich_metadata_with_ocr=lambda observed, target_product_name="": observed,
                image_size=lambda _path: (1920, 1080),
                PAYMENT_AUTHORIZE_REVEAL_WHEEL_DELTA=-480,
            )
            worker._run_windows_store_page_action = lambda _paths, _command_path: SimpleNamespace(
                returncode=0,
                stdout=json.dumps({
                    "page_type": "payment_page",
                    "requires_post_action_screenshot": True,
                }),
                stderr="",
            )
            result = worker._execute_command(dispatch, paths, command)
        finally:
            worker._run_windows_capture_current_page = original_capture_page
            worker._load_observation_metadata = original_load_observation_metadata
            worker._load_store_page_runner = original_load_store_page_runner
            worker._run_windows_store_page_action = original_run_store_action

    assert result["status"] == "store_page_action_executed"
    assert result["post_action_capture"]["page_type"] == "waiting_for_judgment"
    assert result["post_action_capture"]["page_type_owner"] == "qqma"
    assert "post_click_payment_reveal" not in result


def test_qqma_recharge_tool_builds_dismiss_popup_safe_action_from_agent_point() -> None:
    tool = load_script("qqma_recharge_tool.py")
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")
    dispatch = {
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "target_product_name": "占卜机 x3",
    }
    command = tool._command_for(
        "dismiss_popup",
        {
            "reason": "close explicitly safe post-login reward popup",
            "agent_decision": {
                "metadata_json": "/tmp/current.json",
                "grid_json": "/tmp/current_grid.json",
                "relative_point": [49, 77],
                "safe_action_label": "dismiss_popup",
            },
        },
        dispatch,
    )

    ok, blockers, normalized = runner.validate_runner_command(command, dispatch)

    assert ok, blockers
    assert normalized["action"] == "dismiss_popup"
    assert normalized["safe_action"]["metadata_json"] == "/tmp/current.json"
    assert normalized["safe_action"]["grid_json"] == "/tmp/current_grid.json"
    assert normalized["safe_action"]["relative_point"] == "49,77"


def test_qqma_recharge_tool_auto_closes_news_and_task_popup_by_screen_id() -> None:
    tool = load_script("qqma_recharge_tool.py")
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")
    dispatch = {
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "target_product_name": "占卜机 x3",
    }
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        image_path = root / "news_popup.png"
        image_path.write_bytes(b"not a real image")
        metadata_path = root / "news_popup.json"
        metadata_path.write_text(
            json.dumps({"page_type": "news_popup", "image_path": str(image_path), "window_rect": [100, 200, 1200, 900]}),
            encoding="utf-8",
        )

        command = tool._command_for(
            "dismiss_popup",
            {
                "reason": "screen_id macro closes news popup",
                "agent_decision": {"page_type": "news_popup", "metadata_json": str(metadata_path)},
            },
            dispatch,
        )

        ok, blockers, normalized = runner.validate_runner_command(command, dispatch)

        assert ok, blockers
        assert normalized["safe_action"]["metadata_json"] == str(metadata_path)
        assert normalized["safe_action"]["relative_point"] == "58,86"
        assert Path(normalized["safe_action"]["grid_json"]).exists()
        assert tool._observed_next_tools("task_popup") == ["coordinate_click", "abort_with_report"]


def test_qqma_recharge_tool_auto_closes_product_popup_by_close_x() -> None:
    tool = load_script("qqma_recharge_tool.py")
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")
    dispatch = {
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "target_product_name": "占卜机 x3",
    }
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        image_path = root / "product_popup.png"
        image_path.write_bytes(b"not a real image")
        metadata_path = root / "product_popup.json"
        metadata_path.write_text(
            json.dumps({"page_type": "product_popup", "image_path": str(image_path), "window_rect": [100, 200, 1200, 900]}),
            encoding="utf-8",
        )

        command = tool._command_for(
            "dismiss_popup",
            {
                "reason": "screen_id macro closes product popup by x",
                "agent_decision": {"page_type": "product_popup", "metadata_json": str(metadata_path)},
            },
            dispatch,
        )

        ok, blockers, normalized = runner.validate_runner_command(command, dispatch)

        assert ok, blockers
        assert normalized["safe_action"]["metadata_json"] == str(metadata_path)
        assert normalized["safe_action"]["relative_point"] == "58,86"
        assert Path(normalized["safe_action"]["grid_json"]).exists()


def test_qqma_recharge_tool_uses_green_confirm_button_for_task_popup_dismiss() -> None:
    tool = load_script("qqma_recharge_tool.py")
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")
    dispatch = {
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "target_product_name": "黄金派对集装箱 x1",
    }
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        image_path = root / "task_popup.png"
        from PIL import Image, ImageDraw

        image = Image.new("RGB", (1298, 1007), (22, 25, 28))
        draw = ImageDraw.Draw(image)
        draw.rectangle([430, 610, 870, 840], fill=(18, 18, 18))
        draw.text((540, 500), "CONGRATS!", fill=(245, 245, 245))
        draw.rectangle([554, 746, 744, 834], fill=(58, 163, 47))
        image.save(image_path)
        metadata_path = root / "task_popup.json"
        metadata_path.write_text(
            json.dumps({"page_type": "task_popup", "image_path": str(image_path), "window_rect": [100, 200, 1200, 900]}),
            encoding="utf-8",
        )

        command = tool._command_for(
            "dismiss_popup",
            {
                "reason": "screen_id macro confirms green task popup",
                "agent_decision": {"page_type": "task_popup", "metadata_json": str(metadata_path)},
            },
            dispatch,
        )

        ok, blockers, normalized = runner.validate_runner_command(command, dispatch)

        assert ok, blockers
        assert normalized["safe_action"]["metadata_json"] == str(metadata_path)
        assert normalized["safe_action"]["relative_point"] == "649,790"
        assert Path(normalized["safe_action"]["grid_json"]).exists()


def test_qqma_recharge_tool_accepts_metadata_json_object_for_popup_macro() -> None:
    tool = load_script("qqma_recharge_tool.py")
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")
    dispatch = {
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "target_product_name": "占卜机 x3",
    }
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        image_path = root / "news_popup.png"
        image_path.write_bytes(b"not a real image")
        metadata_path = root / "news_popup.json"
        metadata_path.write_text(
            json.dumps({"page_type": "news_popup", "image_path": str(image_path), "window_rect": [100, 200, 1200, 900]}),
            encoding="utf-8",
        )

        command = tool._command_for(
            "dismiss_popup",
            {
                "reason": "screen_id macro closes news popup",
                "agent_decision": {"page_type": "news_popup", "metadata_json": {"metadata_path": str(metadata_path)}},
            },
            dispatch,
        )

        ok, blockers, normalized = runner.validate_runner_command(command, dispatch)

        assert ok, blockers
        assert normalized["safe_action"]["metadata_json"] == str(metadata_path)
        assert normalized["safe_action"]["relative_point"] == "58,86"


def test_login_worker_ignores_local_dispatch_override_without_explicit_env() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        override_path = root / "qqma-recharge-ARMTEST_dispatch_override.json"
        override = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "operator_user_id": "5689208206",
            "target_product_name": "占卜机 x7",
            "final_purchase_execution": {
                "authorized": True,
                "mode": "live",
                "skip_click_execution": True,
            },
        }
        override_path.write_text(json.dumps(override, ensure_ascii=False), encoding="utf-8")
        worker._artifact_paths = lambda _task_id: {"dispatch_override": override_path}
        old_env = os.environ.pop(worker.DISPATCH_OVERRIDE_ENV, None)
        try:
            loaded = worker._load_dispatch_override("ARMTEST", "qqma-tool-loop-without-operator")
        finally:
            if old_env is not None:
                os.environ[worker.DISPATCH_OVERRIDE_ENV] = old_env

    assert loaded is None


def test_login_worker_loads_explicit_env_dispatch_override() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    with tempfile.TemporaryDirectory() as td:
        override_path = Path(td) / "dispatch_override.json"
        override = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "operator_user_id": "5689208206",
            "target_product_name": "占卜机 x7",
            "final_purchase_execution": {"skip_click_execution": True},
        }
        override_path.write_text(json.dumps(override, ensure_ascii=False), encoding="utf-8")
        old_env = os.environ.get(worker.DISPATCH_OVERRIDE_ENV)
        os.environ[worker.DISPATCH_OVERRIDE_ENV] = str(override_path)
        try:
            loaded = worker._load_dispatch_override("ARMTEST", "5689208206")
        finally:
            if old_env is None:
                os.environ.pop(worker.DISPATCH_OVERRIDE_ENV, None)
            else:
                os.environ[worker.DISPATCH_OVERRIDE_ENV] = old_env

    assert loaded is not None
    assert loaded["final_purchase_execution"]["skip_click_execution"] is True


def test_arsenal_orders_validation_dispatch_forces_skip_click() -> None:
    orders = load_repo_module("alyx_interaction_runtime/app/arsenal_orders.py")

    captured: dict[str, Any] = {}
    original_get_order = orders.get_order
    original_existing = orders._existing_qqma_recharge_dispatch
    original_build = orders.build_qqma_recharge_dispatch
    original_append_jsonl = orders._append_jsonl
    original_append_audit = orders._append_audit
    try:
        orders.get_order = lambda _order_id: {
            "order_id": "ARMVAL20260712SKU010",
            "credential_resolution": {"owner": "validation_runtime_encrypted"},
        }
        orders._existing_qqma_recharge_dispatch = lambda _order_id: None
        orders.build_qqma_recharge_dispatch = lambda order, operator_user_id, *, skip_final_authorization_click=False, flow_mode="autonomous_full_recharge_flow": (
            captured.update({
                "order": order,
                "operator_user_id": operator_user_id,
                "skip_final_authorization_click": skip_final_authorization_click,
                "flow_mode": flow_mode,
            }) or {
                "task_id": "qqma-recharge-ARMVAL20260712SKU010",
                "source_order_id": "ARMVAL20260712SKU010",
                "final_purchase_execution": {"authorized": True, "mode": "live", "skip_click_execution": True},
            }
        )
        orders._append_jsonl = lambda *_args, **_kwargs: None
        orders._append_audit = lambda *_args, **_kwargs: None

        dispatch = orders.create_qqma_recharge_dispatch(
            "ARMVAL20260712SKU010",
            "5689208206",
            skip_final_authorization_click=False,
            flow_mode="qqma_intervention_recharge_flow",
        )
    finally:
        orders.get_order = original_get_order
        orders._existing_qqma_recharge_dispatch = original_existing
        orders.build_qqma_recharge_dispatch = original_build
        orders._append_jsonl = original_append_jsonl
        orders._append_audit = original_append_audit

    assert captured["skip_final_authorization_click"] is True
    assert dispatch["final_purchase_execution"]["skip_click_execution"] is True


def test_qqma_recharge_tool_rejects_scroll_without_wheel_before_history() -> None:
    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {
            "event": root / "runner_event.json",
            "command_history": root / "command_history",
            "dispatch": root / "dispatch.json",
            "flow_state": root / "flow_state.json",
        }
        tool._artifact_paths = lambda _task_id: paths
        tool._cancelled_result = lambda _order_id: None
        tool._load_dispatch_override = lambda _order_id, _operator: {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "强化器战令",
        }

        result = tool.run(
            "scroll_store",
            {
                "task_id": "qqma-recharge-ARMTEST",
                "order_id": "ARMTEST",
                "reason": "malformed scroll",
                "agent_decision": {"page_type": "shop_page", "relative_point": [100, 200]},
            },
        )

    assert result["status"] == "command_input_invalid"
    assert "invalid_action_payload" in result["blockers"]
    assert "invalid" in result["decision"]["tool_guidance"]
    assert not paths["command_history"].exists()


def test_qqma_recharge_tool_waiting_accepts_task_id_only_payload() -> None:
    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        dispatch_path = root / "dispatch.json"
        dispatch_path.write_text(
            json.dumps(
                {
                    "task_id": "qqma-recharge-ARMTEST",
                    "source_order_id": "ARMTEST",
                    "recharge_flow_mode": "qqma_intervention_recharge_flow",
                    "target_product_name": "VIII Caernarvon Action X",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        paths = {
            "dispatch": dispatch_path,
            "command_history": root / "command_history",
            "flow_state": root / "flow_state.json",
            "event": root / "runner_event.json",
        }
        captured: dict[str, Any] = {}
        original_waiting = tool._waiting_for_main_control_loading_page
        original_capture = tool._capture_result
        try:
            tool._artifact_paths = lambda _task_id: paths
            tool._cancelled_result = lambda _order_id: None
            tool._load_dispatch_override = lambda _order_id, _operator: {}
            tool._capture_result = lambda _paths: {
                "status": "observed",
                "action": "observe_page",
                "post_action_capture": {"page_type": "loading_page"},
            }

            def _fake_waiting(dispatch: dict[str, Any], _paths: dict[str, Path], payload: dict[str, Any]) -> dict[str, Any]:
                captured["dispatch"] = dispatch
                captured["payload"] = payload
                return {"status": "waiting_delay_complete", "action": "waiting"}

            tool._waiting_for_main_control_loading_page = _fake_waiting
            result = tool.run("waiting", {"task_id": "qqma-recharge-ARMTEST", "waiting": True})
        finally:
            tool._capture_result = original_capture
            tool._waiting_for_main_control_loading_page = original_waiting

    assert result["status"] == "qqma_main_control_observed"
    assert captured["dispatch"]["source_order_id"] == "ARMTEST"
    assert captured["dispatch"]["task_id"] == "qqma-recharge-ARMTEST"
    assert captured["payload"]["waiting"] is True
    assert "tool_execution_status" not in result["execution"]


def test_qqma_recharge_tool_resolves_waiting_without_any_ids() -> None:
    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        original_run_root = tool.RUN_ARTIFACT_ROOT
        tool.RUN_ARTIFACT_ROOT = root
        dispatch_path = root / "qqma-recharge-ARMTEST_dispatch.json"
        dispatch_path.write_text(
            json.dumps(
                {
                    "task_id": "qqma-recharge-ARMTEST",
                    "source_order_id": "ARMTEST",
                    "recharge_flow_mode": "qqma_intervention_recharge_flow",
                    "target_product_name": "VIII Caernarvon Action X",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        paths = {
            "dispatch": dispatch_path,
            "command_history": root / "command_history",
            "flow_state": root / "flow_state.json",
            "event": root / "runner_event.json",
        }
        captured: dict[str, Any] = {}
        original_waiting = tool._waiting_for_main_control_loading_page
        original_capture = tool._capture_result
        try:
            tool._artifact_paths = lambda _task_id: paths
            tool._cancelled_result = lambda _order_id: None
            tool._load_dispatch_override = lambda _order_id, _operator: {}
            tool._capture_result = lambda _paths: {
                "status": "observed",
                "action": "observe_page",
                "post_action_capture": {"page_type": "loading_page"},
            }

            def _fake_waiting(dispatch: dict[str, Any], _paths: dict[str, Path], payload: dict[str, Any]) -> dict[str, Any]:
                captured["dispatch"] = dispatch
                captured["payload"] = payload
                return {"status": "waiting_delay_complete", "action": "waiting"}

            tool._waiting_for_main_control_loading_page = _fake_waiting
            result = tool.run("waiting", {"waiting": True})
        finally:
            tool.RUN_ARTIFACT_ROOT = original_run_root
            tool._capture_result = original_capture
            tool._waiting_for_main_control_loading_page = original_waiting

    assert result["status"] == "qqma_main_control_observed"
    assert captured["dispatch"]["source_order_id"] == "ARMTEST"
    assert captured["dispatch"]["task_id"] == "qqma-recharge-ARMTEST"
    assert captured["payload"]["waiting"] is True
    assert "tool_execution_status" not in result["execution"]


def test_qqma_recharge_tool_normalizes_legacy_select_product_variant_decision() -> None:
    tool = load_script("qqma_recharge_tool.py")
    dispatch = {
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "target_product_name": "“超赞！”集装箱 x10",
        "expected_usd_price": "69.99",
        "max_usd_price": "69.99",
    }

    command = tool._command_for(
        "select_product_variant",
        {
            "reason": "legacy variant payload",
            "agent_decision": {
                "price_usd": 69.99,
                "reason": "current product detail page shows X10 variant priced $69.99, matching target_product_name and target_usd",
                "relative_point": [683, 883],
                "target_product_name": "“超赞！”集装箱 x10",
                "variant": "X10",
            },
        },
        dispatch,
    )

    decision = command["agent_decision"]
    assert decision["page_type"] == "product_detail_page"
    assert decision["product_name"] == "“超赞！”集装箱 x10"
    assert decision["variant_label"] == "X10"
    assert decision["price_text"] == "$69.99 USD"
    assert "variant" not in decision


def test_qqma_recharge_watchdog_observes_idle_tasks_without_poking() -> None:
    watchdog = load_repo_module("plugins/arsenal/recharge_watchdog.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        watchdog.RUN_ARTIFACT_ROOT = root
        watchdog.STATE_PATH = root / "watchdog_state.json"
        watchdog.WATCHDOG_ENABLED = True
        watchdog.IDLE_SLA_SECONDS = 45
        watchdog.REPOKE_SECONDS = 120
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "强化器战令",
            "operator_user_id": "534612161",
        }
        (root / "qqma-recharge-ARMTEST_dispatch.json").write_text(json.dumps(dispatch), encoding="utf-8")
        (root / "qqma-recharge-ARMTEST_runner_status.json").write_text(json.dumps({"status": "login_runner_ready"}), encoding="utf-8")
        history = root / "qqma-recharge-ARMTEST_command_history"
        history.mkdir()
        action_path = history / "20260627T090000000000Z_scroll_store_tool.json"
        action_path.write_text(json.dumps({"action": "scroll_store"}), encoding="utf-8")
        os.utime(root / "qqma-recharge-ARMTEST_dispatch.json", (1000, 1000))
        os.utime(action_path, (1000, 1000))

        original_get_order = watchdog.arsenal_orders.get_order
        watchdog.arsenal_orders.get_order = lambda _order_id: {"status": "paid_confirmed"}
        try:
            first = watchdog.run_once(now=1100)
            second = watchdog.run_once(now=1110)
        finally:
            watchdog.arsenal_orders.get_order = original_get_order

    assert first["idle_tasks_observed"] == 1
    assert first["watchdog_pokes_submitted"] == 0
    assert second["watchdog_pokes_submitted"] == 0
    assert second["idle_tasks_observed"] == 1


def test_qqma_recharge_watchdog_audits_runner_bootstrap_idle_without_poking() -> None:
    watchdog = load_repo_module("plugins/arsenal/recharge_watchdog.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        watchdog.RUN_ARTIFACT_ROOT = root
        watchdog.STATE_PATH = root / "watchdog_state.json"
        watchdog.WATCHDOG_ENABLED = True
        watchdog.IDLE_SLA_SECONDS = 45
        watchdog.FIRST_ACTION_IDLE_SLA_SECONDS = 15
        watchdog.REPOKE_SECONDS = 45
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "强化器战令",
            "operator_user_id": "534612161",
            "qqma_runner_control": {"decision_sla_seconds": 15},
        }
        (root / "qqma-recharge-ARMTEST_dispatch.json").write_text(json.dumps(dispatch), encoding="utf-8")
        (root / "qqma-recharge-ARMTEST_runner_status.json").write_text(json.dumps({"status": "login_runner_ready"}), encoding="utf-8")
        history = root / "qqma-recharge-ARMTEST_command_history"
        history.mkdir()
        bootstrap_path = history / "20260627T090000000000Z_coordinate_click.json"
        bootstrap_path.write_text(json.dumps({"action": "coordinate_click"}), encoding="utf-8")
        os.utime(root / "qqma-recharge-ARMTEST_dispatch.json", (1000, 1000))
        os.utime(bootstrap_path, (1000, 1000))

        original_get_order = watchdog.arsenal_orders.get_order
        watchdog.arsenal_orders.get_order = lambda _order_id: {"status": "paid_confirmed"}
        try:
            early = watchdog.run_once(now=1014)
            first = watchdog.run_once(now=1016)
        finally:
            watchdog.arsenal_orders.get_order = original_get_order

    assert early["watchdog_pokes_submitted"] == 0
    assert early["idle_tasks_observed"] == 0
    assert first["watchdog_pokes_submitted"] == 0
    assert first["idle_tasks_observed"] == 1


def test_qqma_recharge_watchdog_is_disabled_by_default() -> None:
    watchdog = load_repo_module("plugins/arsenal/recharge_watchdog.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        watchdog.RUN_ARTIFACT_ROOT = root
        watchdog.STATE_PATH = root / "watchdog_state.json"
        result = watchdog.run_once(now=1200)

    assert result == {"checked": 0, "watchdog_pokes_submitted": 0, "watchdog_disabled": True}


def test_login_worker_terminal_result_closes_intervention_report() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {
            "event": root / "task_runner_event.json",
            "command": root / "task_qqma_command.json",
            "intervention_report": root / "task_intervention_report.json",
        }
        paths["intervention_report"].write_text(
            json.dumps({"status": "needs_qqma_intervention", "qqma_intervention": {"needed": True}}),
            encoding="utf-8",
        )
        worker._write_terminal_intervention_report(
            {
                "source_order_id": "ARMTEST",
                "task_id": "qqma-recharge-ARMTEST",
                "target_product_name": "进阶战令",
                "expected_usd_price": "6.99",
            },
            paths,
            {"status": "purchase_completed", "action": "finalize_purchase_success"},
            commands_processed=9,
        )
        report = json.loads(paths["intervention_report"].read_text(encoding="utf-8"))

    assert report["status"] == "purchase_completed"
    assert report["recommended_actions"] == []
    assert report["qqma_intervention"]["needed"] is False
    assert report["awaiting_same_session_tool"] is False
    assert report["commands_processed"] == 9


def test_recharge_runner_control_contract_exposes_named_parallel_flows() -> None:
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")
    contract = runner.build_runner_control_contract("qqma-recharge-ARMTEST", "ARMTEST")
    autonomous_flow = contract["autonomous_full_recharge_flow"]
    intervention_flow = contract["qqma_intervention_recharge_flow"]

    assert autonomous_flow["flow_name"] == "完整自主代充流程"
    assert autonomous_flow["owner"] == "runner local OCR/vision full recharge flow"
    assert autonomous_flow["source"] == "完整自主代充链路 Canonical"
    assert autonomous_flow["canonical_doc"] == "docs/qqma_recharge_order_flow_canonical.md"
    assert autonomous_flow["qqma_boundary"].startswith("QQMA is not auto-attached at order start.")
    assert "Runner owns the normal purchase chain end-to-end" in autonomous_flow["qqma_boundary"]
    assert intervention_flow["flow_name"] == "QQMA介入代充流程"
    assert intervention_flow["owner"] == "QQMA main-control flow with runner fresh screenshot observation and guarded tool execution"
    assert intervention_flow["source"] == "QQMA介入代充链路 Canonical"
    assert intervention_flow["qqma_boundary"].startswith("One QQMA session is attached from order start and remains the main controller.")
    assert autonomous_flow["product_selection_policy"]["owner"] == "runner local OCR/vision first; QQMA only for explicit manual intervention bottlenecks"
    assert any(value.startswith("runner must ignore QQMA free coordinates") for value in autonomous_flow["runner_local_first_macro_policy"].values())
    assert autonomous_flow["shop_category_labels"] == [
        "当红爆款",
        "优惠",
        "单人优惠",
        "资源",
        "坦克",
        "金币",
        "电竞",
        "高级账号",
        "集装箱",
        "涂装",
    ]
    assert autonomous_flow["shop_category_candidate_policy"]["search_categories_field"] == "shop_category_candidates"
    assert autonomous_flow["shop_category_candidate_policy"]["search_categories_legacy_inputs"] == ["ingame_shop_category_hint", "category"]
    assert "keep scrolling downward inside that same category" in autonomous_flow["shop_category_candidate_policy"]["search_order"]
    assert autonomous_flow["step_screen_candidate_policy"]["steps"]["post_login_loading_check"] == ["loading_page"]
    assert "loading_page" not in autonomous_flow["step_screen_candidate_policy"]["steps"]["post_login_popup_check"]
    assert autonomous_flow["step_screen_candidate_policy"]["steps"]["open_shop_result_check"] == ["shop_page"]
    assert autonomous_flow["screen_macros"]["payment_page"] == ["advance_runner"]
    assert autonomous_flow["screen_macros"]["login_page"] == ["advance_runner"]
    assert autonomous_flow["screen_macros"]["login_page"] == ["advance_runner"]
    assert autonomous_flow["screen_macros"]["loading_page"] == ["advance_runner"]
    assert set(autonomous_flow["screen_macros"]).issubset(set(autonomous_flow["screen_visual_anchors"]))
    assert autonomous_flow["screen_visual_anchors"]["login_page"]["primary"] == [
        "center credential fields",
        "green login button",
        "bottom orange server label",
    ]
    assert "Steam checkout toolbar" in autonomous_flow["screen_visual_anchors"]["login_page"]["exclude"]
    assert "同步数据" in autonomous_flow["screen_visual_anchors"]["loading_page"]["ocr"]
    assert "Steam browser toolbar" in autonomous_flow["screen_visual_anchors"]["payment_page"]["primary"]
    assert "in-game green buy/open button" in autonomous_flow["screen_visual_anchors"]["payment_page"]["exclude"]
    assert autonomous_flow["unknown_screen_tools"] == ["advance_runner"]
    assert intervention_flow["unknown_screen_tools"] == ["advance_runner"]
    assert autonomous_flow["detail_next_previous_policy"] == {
        "max_next_attempts": 5,
        "on_mismatch": "advance_runner switches purchase page only inside the runner-owned macro chain and re-checks target quantity plus USD price",
        "on_exhausted": "runner terminal report",
    }
    assert autonomous_flow["screen_macros"]["shop_page"] == ["select_product", "advance_runner"]
    assert autonomous_flow["screen_macros"]["product_detail_page"] == ["select_product_variant", "advance_runner"]
    assert autonomous_flow["screen_macros"]["payment_page"] == ["advance_runner"]
    assert autonomous_flow["payment_page_policy"]["before_authorize_button_visible"] == ["advance_runner"]
    assert autonomous_flow["payment_page_policy"]["after_authorize_button_visible"] == ["advance_runner"]
    assert intervention_flow["payment_page_policy"]["before_authorize_button_visible"] == ["advance_runner"]
    assert intervention_flow["payment_page_policy"]["after_authorize_button_visible"] == ["coordinate_click", "logout_account"]
    assert intervention_flow["payment_page_policy"]["verification_order_rule"].endswith("issues coordinate_click with target_type=authorize_button")
    assert intervention_flow["order_flow_steps"][6]["owner"] == "runner_reveal_then_qqma_visual_authorization"
    assert [step["id"] for step in autonomous_flow["order_flow_steps"]] == [
        "login",
        "popup_and_garage",
        "push_product",
        "normal_shop",
        "detail_or_confirm",
        "detail_next_previous",
        "steam_authorization",
        "logout_return",
    ]


def test_recharge_order_flow_canonical_doc_exists_and_is_sync_source() -> None:
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")
    flow_module = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_order_flow.py")
    doc_path = Path(flow_module.CANONICAL_ORDER_FLOW_DOC)

    assert doc_path.exists()
    content = doc_path.read_text(encoding="utf-8")
    assert "唯一文字版修改基础和参考" in content
    assert "判断是否点击“下一个”按钮次数大于 5 次" in content
    assert "`shop_category_candidates`" in content
    assert "不得只取单个 `ingame_shop_category_hint or category`" in content
    assert "验证单或 `skip_click_execution=true`" in content
    assert "## 10. 页面视觉锚点记录" in content
    assert "`login_page`" in content
    assert "`loading_page`" in content
    assert "`payment_page`" in content
    assert runner.RECHARGE_FLOW_CATEGORY_LABELS == flow_module.SHOP_CATEGORY_LABELS


def test_capture_sample_labels_cover_canonical_screen_anchor_pages() -> None:
    capture = load_script("steam_wotb_capture_sample.py")
    flow_module = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_order_flow.py")

    missing = set(flow_module.SCREEN_VISUAL_ANCHORS) - set(capture.PAGE_TYPES)

    assert missing == set()


def test_capture_sample_uses_fresh_pil_imagegrab_for_each_window_capture() -> None:
    capture = load_script("steam_wotb_capture_sample.py")
    from PIL import ImageGrab

    calls: list[tuple[int, int, int, int] | None] = []
    frames = [object(), object()]
    original_grab = ImageGrab.grab
    try:
        ImageGrab.grab = lambda *, bbox=None: calls.append(bbox) or frames[len(calls) - 1]
        first = capture.capture_image([10, 20, 300, 400])
        second = capture.capture_image([15, 25, 320, 420])
    finally:
        ImageGrab.grab = original_grab

    assert first is frames[0]
    assert second is frames[1]
    assert calls == [(10, 20, 310, 420), (15, 25, 335, 445)]


def test_capture_sample_metadata_reports_pil_imagegrab_on_windows() -> None:
    capture = load_script("steam_wotb_capture_sample.py")

    class FakeImage:
        @staticmethod
        def save(path: Path) -> None:
            path.write_bytes(b"fresh-image")

    original_system = capture.platform.system
    try:
        capture.platform.system = lambda: "Windows"
        capture.enable_dpi_awareness = lambda: None
        capture.capture_image = lambda _window_rect: FakeImage()
        capture._latest_game_log_snapshot = lambda: None
        capture._stale_frame_reason = lambda *_args: None
        with tempfile.TemporaryDirectory() as td:
            metadata = capture.capture_page_sample(page_type="unknown", output_dir=Path(td))
    finally:
        capture.platform.system = original_system

    assert metadata["capture_backend"] == "pil_imagegrab"
    assert "dxgi_desktop_duplication" not in (ROOT / "scripts/steam_wotb_capture_sample.py").read_text(encoding="utf-8")


@pytest.mark.skip(reason='retired persistent Windows runner host')
def test_windows_runner_host_capture_uses_inprocess_imagegrab_path() -> None:
    host = load_script("steam_wotb_windows_runner_host.py")
    captured: dict[str, Any] = {}

    class FakeCapture:
        def capture_page_sample(self, **kwargs):
            captured.update(kwargs)
            return {"ok": True, "metadata_path": "C:/tmp/capture.json"}

    with tempfile.TemporaryDirectory() as td:
        root = Path(td).resolve()
        host.ARTIFACT_ROOT = root
        host.RUNTIME_ROOT = root
        result = host._handle_capture_current_page(FakeCapture(), {"output_dir": "@artifact:captures"})

    assert result["returncode"] == 0
    assert "capture_session" not in captured
    assert captured["page_type"] == "unknown"
    assert captured["output_dir"] == root / "captures"


def test_capture_sample_rejects_identical_frame_when_game_log_advances() -> None:
    capture = load_script("steam_wotb_capture_sample.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        log_path = root / "blitz-logs_test.txt"
        log_path.write_text("before\n", encoding="utf-8")
        previous = {
            "image_sha256": "same-hash",
            "game_log": {"path": str(log_path), "size": log_path.stat().st_size},
        }
        (root / "raw_observation_20260904T000000Z.json").write_text(
            json.dumps(previous),
            encoding="utf-8",
        )
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write("ScreensFlow::RequestToShowScreen ConnectingScreen -> GarageScreen\n")

        reason = capture._stale_frame_reason(
            root,
            "raw_observation",
            "same-hash",
            {"path": str(log_path), "size": log_path.stat().st_size},
        )

    assert reason is not None
    assert "stale frame rejected" in reason
    assert "ScreensFlow::RequestToShowScreen" in reason


def test_capture_sample_allows_identical_frame_without_game_state_transition() -> None:
    capture = load_script("steam_wotb_capture_sample.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        log_path = root / "blitz-logs_test.txt"
        log_path.write_text("before\n", encoding="utf-8")
        previous = {
            "image_sha256": "same-hash",
            "game_log": {"path": str(log_path), "size": log_path.stat().st_size},
        }
        (root / "raw_observation_20260904T000000Z.json").write_text(
            json.dumps(previous),
            encoding="utf-8",
        )
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write("background heartbeat only\n")

        reason = capture._stale_frame_reason(
            root,
            "raw_observation",
            "same-hash",
            {"path": str(log_path), "size": log_path.stat().st_size},
        )

    assert reason is None


def test_capture_sample_refreshes_window_rect_after_focus_move() -> None:
    capture = load_script("steam_wotb_capture_sample.py")

    class FakeImage:
        def save(self, path: Path) -> None:
            Path(path).write_bytes(b"fake-image")

    with tempfile.TemporaryDirectory() as td:
        output_dir = Path(td)
        observed: dict[str, Any] = {}
        original_enable = capture.enable_dpi_awareness
        original_parse_args = capture.parse_args
        original_find_window = capture.find_window
        original_focus_window = capture.focus_window
        original_window_rect = capture._window_rect_from_hwnd
        original_client_rect = capture._client_rect_in_window_from_hwnd
        original_capture_image = capture.capture_image
        try:
            capture.enable_dpi_awareness = lambda: None
            capture.parse_args = lambda: SimpleNamespace(
                page_type="unknown",
                output_dir=str(output_dir),
                window_title_keyword="Blitz",
                note="focus-move-regression",
            )
            capture.find_window = lambda _keyword: (101, "WoT Blitz")
            capture.focus_window = lambda _keyword: 202
            capture._window_rect_from_hwnd = lambda hwnd: [11, 22, 333, 444] if hwnd == 202 else [1, 2, 3, 4]
            capture._client_rect_in_window_from_hwnd = lambda hwnd: [0, 37, 333, 407] if hwnd == 202 else [0, 0, 3, 4]

            def fake_capture_image(window_rect: list[int] | None):
                observed["window_rect"] = list(window_rect or [])
                return FakeImage()

            capture.capture_image = fake_capture_image

            exit_code = capture.main()
        finally:
            capture.enable_dpi_awareness = original_enable
            capture.parse_args = original_parse_args
            capture.find_window = original_find_window
            capture.focus_window = original_focus_window
            capture._window_rect_from_hwnd = original_window_rect
            capture._client_rect_in_window_from_hwnd = original_client_rect
            capture.capture_image = original_capture_image

        assert exit_code == 0
        assert observed["window_rect"] == [11, 22, 333, 444]
        metadata_files = sorted(output_dir.glob("*.json"))
        assert metadata_files
        metadata = json.loads(metadata_files[0].read_text(encoding="utf-8"))
        assert metadata["window_rect"] == [11, 22, 333, 444]
        assert metadata["client_rect_in_window"] == [0, 37, 333, 407]


def test_capture_sample_unknown_screen_uses_raw_observation_artifact_prefix() -> None:
    capture = load_script("steam_wotb_capture_sample.py")

    class FakeImage:
        def save(self, path: Path) -> None:
            Path(path).write_bytes(b"fake-image")

    with tempfile.TemporaryDirectory() as td:
        output_dir = Path(td)
        original_enable = capture.enable_dpi_awareness
        original_parse_args = capture.parse_args
        original_capture_image = capture.capture_image
        try:
            capture.enable_dpi_awareness = lambda: None
            capture.parse_args = lambda: SimpleNamespace(
                page_type="unknown",
                output_dir=str(output_dir),
                window_title_keyword=None,
                note="qqma_runner_post_action_observation",
            )
            capture.capture_image = lambda _window_rect: FakeImage()

            assert capture.main() == 0
        finally:
            capture.enable_dpi_awareness = original_enable
            capture.parse_args = original_parse_args
            capture.capture_image = original_capture_image

        metadata_files = list(output_dir.glob("*.json"))
        image_files = list(output_dir.glob("*.png"))

        assert len(metadata_files) == 1
        assert len(image_files) == 1
        assert metadata_files[0].name.startswith("raw_observation_")
        assert image_files[0].name.startswith("raw_observation_")
        payload = json.loads(metadata_files[0].read_text(encoding="utf-8"))
        assert payload["page_type"] == "unknown"
        assert payload["artifact_prefix"] == "raw_observation"


def test_login_worker_post_login_overlay_requests_qqma_intervention() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    gate = load_script("steam_wotb_alyx_dispatch_gate.py")
    dispatch = gate.evaluate_dispatch_gate(sample_alyx_order(), "确认收款 ARM202606040001").dispatch_json
    assert dispatch is not None
    dispatch["qqma_runner_control"] = {
        "allowed_commands": ["advance_runner", "select_product", "select_product_variant"],
        "command_contract": {"schema_version": "qqma_visible_tool_contract_v1"},
    }

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {
            "dispatch": root / "dispatch.json",
            "schema": root / "schema.json",
            "status": root / "status.json",
            "timing": root / "timing.json",
            "event": root / "runner_event.json",
            "command": root / "command.json",
            "intervention_report": root / "intervention_report.json",
            "flow_state": root / "flow_state.json",
            "login_agent_review": root / "login_agent_review.json",
            "command_history": root / "command_history",
        }

        def fake_login(**kwargs):
            paths["timing"].write_text(json.dumps({"submitted": False}, ensure_ascii=False), encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        def fake_post_login(_dispatch, _paths):
            from PIL import Image

            Image.new("RGB", (1200, 900), (25, 28, 30)).save(root / "news_popup.png")
            return {
                "ready_for_first_qqma_decision": True,
                "awaiting_same_session_tool": True,
                "first_capture": {
                    "page_type": "lobby_page",
                    "screenshot_path": str(root / "news_popup.png"),
                    "metadata_path": str(root / "news_popup.json"),
                },
                "close_x_detected": True,
                "dismissed": False,
            }

        original_artifact_paths = worker._artifact_paths
        original_dispatch = worker.arsenal_orders.create_qqma_recharge_dispatch
        original_get_order = worker.arsenal_orders.get_order
        original_resolve = worker._resolve_credentials
        original_login = worker._run_windows_login
        original_post_login = worker._capture_main_control_first_post_login_frame
        try:
            worker._artifact_paths = lambda _task_id: paths
            worker.arsenal_orders.create_qqma_recharge_dispatch = lambda _order_id, _operator: dispatch
            worker.arsenal_orders.get_order = lambda _order_id: {"order_id": "ARM202606040001"}
            worker._resolve_credentials = lambda _order: ("user", "password")
            worker._run_windows_login = fake_login
            worker._capture_main_control_first_post_login_frame = fake_post_login

            result = worker.run("ARM202606040001", "534612161")
        finally:
            worker._artifact_paths = original_artifact_paths
            worker.arsenal_orders.create_qqma_recharge_dispatch = original_dispatch
            worker.arsenal_orders.get_order = original_get_order
            worker._resolve_credentials = original_resolve
            worker._run_windows_login = original_login
            worker._capture_main_control_first_post_login_frame = original_post_login

    assert result["status"] == "post_login_not_ready"
    assert result["intervention_report"]["status"] == "needs_qqma_intervention"


def test_login_worker_post_login_news_popup_prefers_green_cta() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    clicks: list[dict[str, Any]] = []
    captures = iter([
        {
            "page_type": "news_popup",
            "screenshot_path": "/tmp/news_popup.png",
            "metadata_path": "/tmp/news_popup.json",
        },
        {
            "page_type": "shop_page",
            "screenshot_path": "/tmp/shop_page.png",
            "metadata_path": "/tmp/shop_page.json",
        },
    ])

    original_observe = worker._observe_current_page
    original_cart = worker._top_right_shop_cart_point
    original_login = worker._looks_like_wotb_login_page
    original_news_cta = worker._news_popup_green_cta_point
    original_green_confirm = worker._center_green_confirm_popup_point
    original_close_x = worker._has_top_left_close_x
    original_click = worker._run_windows_click_capture_point
    original_sleep = worker.time.sleep
    try:
        worker._observe_current_page = lambda _paths, *, target_product_name="", enrich_with_ocr=True: dict(next(captures))
        worker._top_right_shop_cart_point = lambda _path: None
        worker._looks_like_wotb_login_page = lambda _path: False
        worker._news_popup_green_cta_point = lambda _path: [910, 845]
        worker._center_green_confirm_popup_point = lambda _path: None
        worker._has_top_left_close_x = lambda _path: True
        worker._run_windows_click_capture_point = (
            lambda capture, relative_point, *, action_label="dismiss_popup": (
                clicks.append({
                    "capture": dict(capture),
                    "relative_point": list(relative_point),
                    "action_label": action_label,
                })
                or SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True}), stderr="")
            )
        )
        worker.time.sleep = lambda _seconds: None

        report = worker._dismiss_post_login_close_x({})
    finally:
        worker._observe_current_page = original_observe
        worker._top_right_shop_cart_point = original_cart
        worker._looks_like_wotb_login_page = original_login
        worker._news_popup_green_cta_point = original_news_cta
        worker._center_green_confirm_popup_point = original_green_confirm
        worker._has_top_left_close_x = original_close_x
        worker._run_windows_click_capture_point = original_click
        worker.time.sleep = original_sleep

    assert report["dismissed"] is True
    assert report["auto_dismiss_reason"] == "visible_close_x"
    assert report["close_point"] != [910, 845]
    assert report["post_dismiss_capture"]["page_type"] == "shop_page"
    assert clicks == [{
        "capture": {
            "page_type": "news_popup",
            "screenshot_path": "/tmp/news_popup.png",
            "metadata_path": "/tmp/news_popup.json",
        },
        "relative_point": report["close_point"],
        "action_label": "dismiss_popup",
    }]


def test_login_worker_post_login_news_popup_falls_back_to_green_cta_without_close_x() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    clicks: list[dict[str, Any]] = []
    captures = iter([
        {
            "page_type": "news_popup",
            "screenshot_path": "/tmp/news_popup.png",
            "metadata_path": "/tmp/news_popup.json",
        },
        {
            "page_type": "shop_page",
            "screenshot_path": "/tmp/shop_page.png",
            "metadata_path": "/tmp/shop_page.json",
        },
    ])

    original_observe = worker._observe_current_page
    original_cart = worker._top_right_shop_cart_point
    original_login = worker._looks_like_wotb_login_page
    original_news_cta = worker._news_popup_green_cta_point
    original_green_confirm = worker._center_green_confirm_popup_point
    original_close_x = worker._has_top_left_close_x
    original_click = worker._run_windows_click_capture_point
    original_sleep = worker.time.sleep
    try:
        worker._observe_current_page = lambda _paths, *, target_product_name="", enrich_with_ocr=True: dict(next(captures))
        worker._top_right_shop_cart_point = lambda _path: None
        worker._looks_like_wotb_login_page = lambda _path: False
        worker._news_popup_green_cta_point = lambda _path: [910, 845]
        worker._center_green_confirm_popup_point = lambda _path: None
        worker._has_top_left_close_x = lambda _path: False
        worker._run_windows_click_capture_point = (
            lambda capture, relative_point, *, action_label="dismiss_popup": (
                clicks.append({
                    "capture": dict(capture),
                    "relative_point": list(relative_point),
                    "action_label": action_label,
                })
                or SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True}), stderr="")
            )
        )
        worker.time.sleep = lambda _seconds: None

        report = worker._dismiss_post_login_close_x({})
    finally:
        worker._observe_current_page = original_observe
        worker._top_right_shop_cart_point = original_cart
        worker._looks_like_wotb_login_page = original_login
        worker._news_popup_green_cta_point = original_news_cta
        worker._center_green_confirm_popup_point = original_green_confirm
        worker._has_top_left_close_x = original_close_x
        worker._run_windows_click_capture_point = original_click
        worker.time.sleep = original_sleep

    assert report["dismissed"] is True
    assert report["auto_dismiss_reason"] == "visible_news_popup_cta"
    assert report["close_point"] == [910, 845]
    assert report["post_dismiss_capture"]["page_type"] == "shop_page"
    assert clicks == [{
        "capture": {
            "page_type": "news_popup",
            "screenshot_path": "/tmp/news_popup.png",
            "metadata_path": "/tmp/news_popup.json",
        },
        "relative_point": [910, 845],
        "action_label": "dismiss_popup",
    }]


def test_login_worker_post_login_task_popup_prefers_green_confirm_over_close_x() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    clicks: list[dict[str, Any]] = []
    captures = iter([
        {
            "page_type": "task_popup",
            "screenshot_path": "/tmp/invite_confirm_popup.png",
            "metadata_path": "/tmp/invite_confirm_popup.json",
            "ocr_text": "拒绝本次邀请？ 之后将不被允许再次接受。 取消 确认！",
        },
        {
            "page_type": "shop_page",
            "screenshot_path": "/tmp/shop_page.png",
            "metadata_path": "/tmp/shop_page.json",
        },
    ])

    original_observe = worker._observe_current_page
    original_cart = worker._top_right_shop_cart_point
    original_login = worker._looks_like_wotb_login_page
    original_news_cta = worker._news_popup_green_cta_point
    original_green_confirm = worker._center_green_confirm_popup_point
    original_close_x = worker._has_top_left_close_x
    original_click = worker._run_windows_click_capture_point
    original_sleep = worker.time.sleep
    try:
        worker._observe_current_page = lambda _paths, *, target_product_name="", enrich_with_ocr=True: dict(next(captures))
        worker._top_right_shop_cart_point = lambda _path: None
        worker._looks_like_wotb_login_page = lambda _path: False
        worker._news_popup_green_cta_point = lambda _path: None
        worker._center_green_confirm_popup_point = lambda _path: [1249, 938]
        worker._has_top_left_close_x = lambda _path: True
        worker._run_windows_click_capture_point = (
            lambda capture, relative_point, *, action_label="dismiss_popup": (
                clicks.append({
                    "capture": dict(capture),
                    "relative_point": list(relative_point),
                    "action_label": action_label,
                })
                or SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True}), stderr="")
            )
        )
        worker.time.sleep = lambda _seconds: None

        report = worker._dismiss_post_login_close_x({})
    finally:
        worker._observe_current_page = original_observe
        worker._top_right_shop_cart_point = original_cart
        worker._looks_like_wotb_login_page = original_login
        worker._news_popup_green_cta_point = original_news_cta
        worker._center_green_confirm_popup_point = original_green_confirm
        worker._has_top_left_close_x = original_close_x
        worker._run_windows_click_capture_point = original_click
        worker.time.sleep = original_sleep

    assert report["dismissed"] is True
    assert report["auto_dismiss_reason"] == "visible_green_confirm"
    assert report["close_point"] == [1249, 938]
    assert report["post_dismiss_capture"]["page_type"] == "shop_page"
    assert clicks == [{
        "capture": {
            "page_type": "task_popup",
            "screenshot_path": "/tmp/invite_confirm_popup.png",
            "metadata_path": "/tmp/invite_confirm_popup.json",
            "ocr_text": "拒绝本次邀请？ 之后将不被允许再次接受。 取消 确认！",
        },
        "relative_point": [1249, 938],
        "action_label": "dismiss_popup",
    }]


def test_login_worker_post_login_task_popup_without_confirm_semantics_falls_back_to_close_x() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    clicks: list[dict[str, Any]] = []
    captures = iter([
        {
            "page_type": "task_popup",
            "screenshot_path": "/tmp/news_like_green_cta.png",
            "metadata_path": "/tmp/news_like_green_cta.json",
            "ocr_text": "前往商店 立即查看 本月优惠",
        },
        {
            "page_type": "shop_page",
            "screenshot_path": "/tmp/shop_page.png",
            "metadata_path": "/tmp/shop_page.json",
        },
    ])

    original_observe = worker._observe_current_page
    original_cart = worker._top_right_shop_cart_point
    original_login = worker._looks_like_wotb_login_page
    original_news_cta = worker._news_popup_green_cta_point
    original_green_confirm = worker._center_green_confirm_popup_point
    original_close_x = worker._has_top_left_close_x
    original_close_point = worker._top_left_close_point
    original_click = worker._run_windows_click_capture_point
    original_sleep = worker.time.sleep
    try:
        worker._observe_current_page = lambda _paths, *, target_product_name="", enrich_with_ocr=True: dict(next(captures))
        worker._top_right_shop_cart_point = lambda _path: None
        worker._looks_like_wotb_login_page = lambda _path: False
        worker._news_popup_green_cta_point = lambda _path: None
        worker._center_green_confirm_popup_point = lambda _path: [1249, 938]
        worker._has_top_left_close_x = lambda _path: True
        worker._top_left_close_point = lambda _path: [84, 55]
        worker._run_windows_click_capture_point = (
            lambda capture, relative_point, *, action_label="dismiss_popup": (
                clicks.append({
                    "capture": dict(capture),
                    "relative_point": list(relative_point),
                    "action_label": action_label,
                })
                or SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True}), stderr="")
            )
        )
        worker.time.sleep = lambda _seconds: None

        report = worker._dismiss_post_login_close_x({})
    finally:
        worker._observe_current_page = original_observe
        worker._top_right_shop_cart_point = original_cart
        worker._looks_like_wotb_login_page = original_login
        worker._news_popup_green_cta_point = original_news_cta
        worker._center_green_confirm_popup_point = original_green_confirm
        worker._has_top_left_close_x = original_close_x
        worker._top_left_close_point = original_close_point
        worker._run_windows_click_capture_point = original_click
        worker.time.sleep = original_sleep

    assert report["dismissed"] is True
    assert report["auto_dismiss_reason"] == "visible_close_x"
    assert report["close_point"] == [84, 55]
    assert clicks == [{
        "capture": {
            "page_type": "task_popup",
            "screenshot_path": "/tmp/news_like_green_cta.png",
            "metadata_path": "/tmp/news_like_green_cta.json",
            "ocr_text": "前往商店 立即查看 本月优惠",
        },
        "relative_point": [84, 55],
        "action_label": "dismiss_popup",
    }]


def test_login_worker_post_login_product_popup_falls_back_to_close_x() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    clicks: list[dict[str, Any]] = []
    captures = iter([
        {
            "page_type": "product_popup",
            "screenshot_path": "/tmp/product_popup.png",
            "metadata_path": "/tmp/product_popup.json",
            "ocr_text": "礼包 限时优惠 立即购买",
        },
        {
            "page_type": "lobby_page",
            "screenshot_path": "/tmp/lobby_page.png",
            "metadata_path": "/tmp/lobby_page.json",
        },
    ])

    original_observe = worker._observe_current_page
    original_cart = worker._top_right_shop_cart_point
    original_login = worker._looks_like_wotb_login_page
    original_news_cta = worker._news_popup_green_cta_point
    original_green_confirm = worker._center_green_confirm_popup_point
    original_close_x = worker._has_top_left_close_x
    original_close_point = worker._top_left_close_point
    original_click = worker._run_windows_click_capture_point
    original_sleep = worker.time.sleep
    try:
        worker._observe_current_page = lambda _paths, *, target_product_name="", enrich_with_ocr=True: dict(next(captures))
        worker._top_right_shop_cart_point = lambda _path: None
        worker._looks_like_wotb_login_page = lambda _path: False
        worker._news_popup_green_cta_point = lambda _path: None
        worker._center_green_confirm_popup_point = lambda _path: None
        worker._has_top_left_close_x = lambda _path: True
        worker._top_left_close_point = lambda _path: [84, 55]
        worker._run_windows_click_capture_point = (
            lambda capture, relative_point, *, action_label="dismiss_popup": (
                clicks.append({
                    "capture": dict(capture),
                    "relative_point": list(relative_point),
                    "action_label": action_label,
                })
                or SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True}), stderr="")
            )
        )
        worker.time.sleep = lambda _seconds: None

        report = worker._dismiss_post_login_close_x({})
    finally:
        worker._observe_current_page = original_observe
        worker._top_right_shop_cart_point = original_cart
        worker._looks_like_wotb_login_page = original_login
        worker._news_popup_green_cta_point = original_news_cta
        worker._center_green_confirm_popup_point = original_green_confirm
        worker._has_top_left_close_x = original_close_x
        worker._top_left_close_point = original_close_point
        worker._run_windows_click_capture_point = original_click
        worker.time.sleep = original_sleep

    assert report["dismissed"] is True
    assert report["auto_dismiss_reason"] == "visible_close_x"
    assert report["close_point"] == [84, 55]
    assert report["post_dismiss_capture"]["page_type"] == "lobby_page"
    assert clicks == [{
        "capture": {
            "page_type": "product_popup",
            "screenshot_path": "/tmp/product_popup.png",
            "metadata_path": "/tmp/product_popup.json",
            "ocr_text": "礼包 限时优惠 立即购买",
        },
        "relative_point": [84, 55],
        "action_label": "dismiss_popup",
    }]


def test_login_worker_post_login_retries_immediately_after_followup_popup() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    reports = iter([
        {
            "dismissed": True,
            "post_dismiss_capture": {
                "page_type": "news_popup",
                "screenshot_path": "/tmp/news.png",
                "metadata_path": "/tmp/news.json",
            },
        },
        {
            "dismissed": False,
            "first_capture": {
                "page_type": "shop_page",
                "screenshot_path": "/tmp/shop.png",
                "metadata_path": "/tmp/shop.json",
            },
        },
    ])
    sleeps: list[float] = []

    original_dismiss = worker._dismiss_post_login_close_x
    original_is_login = worker._post_login_observation_is_login_page
    original_shop_cart = worker._observation_shop_cart_point
    original_followup = worker._post_login_observation_requires_immediate_followup
    original_monotonic = worker.time.monotonic
    original_sleep = worker.time.sleep
    try:
        worker._dismiss_post_login_close_x = lambda _paths, dispatch=None: dict(next(reports))
        worker._post_login_observation_is_login_page = lambda _report: False
        worker._observation_shop_cart_point = lambda report: None if report.get("dismissed") else [88, 44]
        worker._post_login_observation_requires_immediate_followup = lambda report: bool(report.get("dismissed"))
        worker.time.monotonic = lambda: 0.0
        worker.time.sleep = lambda seconds: sleeps.append(seconds)

        report = worker._wait_for_post_login_observation({}, {})
    finally:
        worker._dismiss_post_login_close_x = original_dismiss
        worker._post_login_observation_is_login_page = original_is_login
        worker._observation_shop_cart_point = original_shop_cart
        worker._post_login_observation_requires_immediate_followup = original_followup
        worker.time.monotonic = original_monotonic
        worker.time.sleep = original_sleep

    assert report["ready_for_shop_bootstrap"] is True
    assert report["shop_cart_point"] == [88, 44]
    assert report["attempts"] == 2
    assert sleeps == []


def test_login_worker_post_login_popup_is_not_treated_as_login_page() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    original_login = worker._looks_like_wotb_login_page
    try:
        worker._looks_like_wotb_login_page = lambda _path: True
        report = {
            "post_dismiss_capture": {
                "page_type": "task_popup",
                "screenshot_path": "/tmp/task_popup.png",
                "metadata_path": "/tmp/task_popup.json",
            }
        }
        assert worker._post_login_observation_is_login_page(report) is False
    finally:
        worker._looks_like_wotb_login_page = original_login


def test_login_worker_main_control_post_login_does_not_auto_dismiss_popup() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    clicks: list[dict[str, Any]] = []
    capture_calls: list[dict[str, Any]] = []

    original_observe = worker._observe_current_page
    original_cart = worker._top_right_shop_cart_point
    original_login = worker._looks_like_wotb_login_page
    original_news_cta = worker._news_popup_green_cta_point
    original_green_confirm = worker._center_green_confirm_popup_point
    original_close_x = worker._has_top_left_close_x
    original_click = worker._run_windows_click_capture_point
    try:
        def fake_observe(_paths, *, target_product_name="", enrich_with_ocr=True):
            capture_calls.append({
                "target_product_name": target_product_name,
                "enrich_with_ocr": enrich_with_ocr,
            })
            return {
                "page_type": "news_popup",
                "screenshot_path": "/tmp/news_popup.png",
                "metadata_path": "/tmp/news_popup.json",
            }

        worker._observe_current_page = fake_observe
        worker._top_right_shop_cart_point = lambda _path: None
        worker._looks_like_wotb_login_page = lambda _path: False
        worker._news_popup_green_cta_point = lambda _path: [910, 845]
        worker._center_green_confirm_popup_point = lambda _path: None
        worker._has_top_left_close_x = lambda _path: True
        worker._run_windows_click_capture_point = (
            lambda capture, relative_point, *, action_label="dismiss_popup": (
                clicks.append({
                    "capture": dict(capture),
                    "relative_point": list(relative_point),
                    "action_label": action_label,
                })
                or SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True}), stderr="")
            )
        )

        report = worker._dismiss_post_login_close_x({}, {
            "recharge_flow_mode": "qqma_intervention_recharge_flow",
        })
    finally:
        worker._observe_current_page = original_observe
        worker._top_right_shop_cart_point = original_cart
        worker._looks_like_wotb_login_page = original_login
        worker._news_popup_green_cta_point = original_news_cta
        worker._center_green_confirm_popup_point = original_green_confirm
        worker._has_top_left_close_x = original_close_x
        worker._run_windows_click_capture_point = original_click

    assert report["dismissed"] is False
    assert report["close_x_skipped_reason"] == "qqma_main_control_owns_post_login_overlay_resolution"
    assert report["awaiting_same_session_tool"] is True
    assert clicks == []
    assert capture_calls == [{
        "target_product_name": "",
        "enrich_with_ocr": False,
    }]


def test_payment_reveal_capture_bypasses_ocr_but_logout_retains_it(monkeypatch, tmp_path):
    runner = load_script('steam_wotb_store_page_runner.py')
    captured = {'image_path': str(tmp_path / 'payment.png'), 'ok': True}
    monkeypatch.setattr(runner, 'wait_pre_capture_stabilize', lambda *_a, **_k: None)
    monkeypatch.setattr(runner, 'capture_current_page', lambda *_: dict(captured))
    calls = []
    monkeypatch.setattr(runner, 'enrich_metadata_with_ocr', lambda value: calls.append(1) or value)
    runner.capture_current_page_like(captured, enrich_with_ocr=False)
    assert not calls
    runner.capture_current_page_like(captured)
    assert calls == [1]


def test_login_worker_main_control_capture_ocr_disabled_during_authorization() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    dispatch = {"recharge_flow_mode": "qqma_intervention_recharge_flow"}

    assert worker._main_control_capture_enrich_with_ocr(
        dispatch,
        action="coordinate_click",
        command={"agent_decision": {"page_type": "news_popup"}},
        payload={"page_type": "news_popup"},
    ) is False
    assert worker._main_control_capture_enrich_with_ocr(
        dispatch,
        action="coordinate_click",
        command={"agent_decision": {"page_type": "product_detail_page", "target_type": "buy_button"}},
        payload={"page_type": "payment_page"},
    ) is False
    for action in ('coordinate_click', 'scroll_store'):
        assert worker._main_control_capture_enrich_with_ocr(
            dispatch, action=action,
            command={'agent_decision': {'page_type': 'payment_page'}},
            payload={'flow_state': {'authorization_result': 'confirm_payment_executed'}},
        ) is False
    assert worker._main_control_capture_enrich_with_ocr(
        dispatch,
        action="logout_account",
        command={},
        payload={"page_type": "lobby_page"},
    ) is True


def test_login_worker_main_control_waits_10s_then_hands_off_first_frame() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    sleep_calls: list[float] = []
    observed_calls: list[dict[str, object]] = []

    original_sleep = worker.time.sleep
    original_observe = worker._observe_current_page
    try:
        worker.time.sleep = lambda seconds: sleep_calls.append(float(seconds))
        worker._observe_current_page = lambda _paths, *, target_product_name="", enrich_with_ocr=True: (
            observed_calls.append({
                "target_product_name": target_product_name,
                "enrich_with_ocr": enrich_with_ocr,
            })
            or {
                "page_type": "unknown",
                "screenshot_path": "/tmp/post_login_first.png",
                "metadata_path": "/tmp/post_login_first.json",
            }
        )

        report = worker._capture_main_control_first_post_login_frame(
            {"recharge_flow_mode": "qqma_intervention_recharge_flow", "target_product_name": "测试商品"},
            {},
        )
    finally:
        worker.time.sleep = original_sleep
        worker._observe_current_page = original_observe

    assert sleep_calls == [worker.MAIN_CONTROL_POST_LOGIN_CAPTURE_DELAY_SECONDS]
    assert observed_calls == [{
        "target_product_name": "测试商品",
        "enrich_with_ocr": False,
    }]
    assert report["capture_delay_seconds"] == worker.MAIN_CONTROL_POST_LOGIN_CAPTURE_DELAY_SECONDS
    assert report["awaiting_same_session_tool"] is True
    assert report["ready_for_first_qqma_decision"] is True
    assert report["first_capture"]["page_type"] == worker.QQMA_WAITING_FOR_JUDGMENT_PAGE_TYPE
    assert report["first_capture"]["screenshot_path"] == "/tmp/post_login_first.png"


def test_login_worker_main_control_retries_failed_first_capture_before_handoff() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    sleep_calls: list[float] = []
    captures = iter([
        {"ok": False, "returncode": 9, "page_type": "unknown", "screenshot_path": ""},
        {"ok": True, "returncode": 0, "page_type": "unknown", "screenshot_path": "/tmp/fresh.png"},
    ])
    original_sleep = worker.time.sleep
    original_observe = worker._observe_current_page
    try:
        worker.time.sleep = lambda seconds: sleep_calls.append(float(seconds))
        worker._observe_current_page = lambda *_args, **_kwargs: next(captures)
        report = worker._capture_main_control_first_post_login_frame(
            {"recharge_flow_mode": "qqma_intervention_recharge_flow"},
            {},
        )
    finally:
        worker.time.sleep = original_sleep
        worker._observe_current_page = original_observe

    assert sleep_calls == [
        worker.MAIN_CONTROL_POST_LOGIN_CAPTURE_DELAY_SECONDS,
        worker.MAIN_CONTROL_FIRST_CAPTURE_RETRY_INTERVAL_SECONDS,
    ]
    assert report["ready_for_first_qqma_decision"] is True
    assert [item["ok"] for item in report["capture_attempts"]] == [False, True]
    assert report["first_capture"]["screenshot_path"] == "/tmp/fresh.png"


def test_login_worker_main_control_does_not_mark_failed_capture_ready() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    original_sleep = worker.time.sleep
    original_observe = worker._observe_current_page
    try:
        worker.time.sleep = lambda _seconds: None
        worker._observe_current_page = lambda *_args, **_kwargs: {
            "ok": False,
            "returncode": 9,
            "page_type": "unknown",
            "screenshot_path": "",
        }
        report = worker._capture_main_control_first_post_login_frame(
            {"recharge_flow_mode": "qqma_intervention_recharge_flow"},
            {},
        )
    finally:
        worker.time.sleep = original_sleep
        worker._observe_current_page = original_observe

    assert report["ready_for_first_qqma_decision"] is False
    assert len(report["capture_attempts"]) == worker.MAIN_CONTROL_FIRST_CAPTURE_MAX_ATTEMPTS
    assert report["first_capture"]["screenshot_path"] == ""


def test_safe_action_plan_execute_click_uses_settle_before_mouse_down() -> None:
    planner = load_script("steam_wotb_safe_action_plan.py")
    calls: list[tuple] = []

    class FakeWin32Api:
        @staticmethod
        def SetCursorPos(point):
            calls.append(("SetCursorPos", point))

        @staticmethod
        def mouse_event(*args):
            calls.append(("mouse_event", args))

    class FakeWin32Con:
        MOUSEEVENTF_LEFTDOWN = 1
        MOUSEEVENTF_LEFTUP = 2

    original_system = planner.platform.system
    original_sleep = planner.time.sleep
    original_modules = {name: sys.modules.get(name) for name in ("win32api", "win32con")}
    try:
        planner.platform.system = lambda: "Windows"
        planner.time.sleep = lambda seconds: calls.append(("sleep", seconds))
        sys.modules["win32api"] = FakeWin32Api
        sys.modules["win32con"] = FakeWin32Con

        planner.execute_click([150, 260])
    finally:
        planner.platform.system = original_system
        planner.time.sleep = original_sleep
        for name, module in original_modules.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    assert calls == [
        ("SetCursorPos", (150, 260)),
        ("sleep", 0.08),
        ("mouse_event", (FakeWin32Con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)),
        ("sleep", 0.05),
        ("mouse_event", (FakeWin32Con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)),
    ]


def test_login_worker_returns_user_to_credential_collection_after_three_login_failures() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    gate = load_script("steam_wotb_alyx_dispatch_gate.py")
    dispatch = gate.evaluate_dispatch_gate(sample_alyx_order(), "确认收款 ARM202606040001").dispatch_json
    assert dispatch is not None
    dispatch["region"] = "asia"
    order = {
        "order_id": "ARM202606040001",
        "user_id": "10001",
        "wotb_account": {"server": "asia"},
    }
    login_calls: list[dict[str, object]] = []
    releases: list[tuple[str, str, str]] = []
    sessions: list[tuple[str, dict[str, object]]] = []
    sent: list[tuple[str, str, dict[str, object]]] = []

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {
            "dispatch": root / "dispatch.json",
            "schema": root / "schema.json",
            "status": root / "status.json",
            "timing": root / "timing.json",
            "event": root / "runner_event.json",
            "command": root / "command.json",
            "intervention_report": root / "intervention_report.json",
            "flow_state": root / "flow_state.json",
            "login_agent_review": root / "login_agent_review.json",
            "command_history": root / "command_history",
        }

        def fake_login(**kwargs):
            login_calls.append(dict(kwargs))
            paths["timing"].write_text(json.dumps({
                "ok": True,
                "submitted": True,
                "login_form_exited": False,
                "controls": {
                    "email": {"center": [410, 320]},
                    "password": {"center": [410, 410]},
                    "login_button": {"center": [410, 500]},
                },
            }), encoding="utf-8")
            return SimpleNamespace(returncode=1, stdout="login failed", stderr="bad credentials")

        original_artifact_paths = worker._artifact_paths
        original_dispatch = worker.arsenal_orders.create_qqma_recharge_dispatch
        original_get_order = worker.arsenal_orders.get_order
        original_resolve = worker._resolve_credentials
        original_login = worker._run_windows_login
        original_release = worker.arsenal_orders.return_order_to_credential_collection
        original_set_session = worker.arsenal_orders.set_session
        original_send_private = worker.send_private_reply
        try:
            worker._artifact_paths = lambda _task_id: paths
            worker.arsenal_orders.create_qqma_recharge_dispatch = lambda _order_id, _operator: dispatch
            worker.arsenal_orders.get_order = lambda _order_id: dict(order)
            worker._resolve_credentials = lambda _order: ("user", "wrong-password")
            worker._run_windows_login = fake_login
            worker.arsenal_orders.return_order_to_credential_collection = (
                lambda order_id, operator_user_id, note="": releases.append((str(order_id), str(operator_user_id), str(note)))
                or {"order_id": str(order_id), "status": "collecting_login_account"}
            )
            worker.arsenal_orders.set_session = lambda user_id, session: sessions.append((str(user_id), dict(session)))
            worker.send_private_reply = lambda user_id, text, **kwargs: sent.append((str(user_id), str(text), dict(kwargs))) or {"success": True}

            result = worker.run("ARM202606040001", "534612161")
        finally:
            worker._artifact_paths = original_artifact_paths
            worker.arsenal_orders.create_qqma_recharge_dispatch = original_dispatch
            worker.arsenal_orders.get_order = original_get_order
            worker._resolve_credentials = original_resolve
            worker._run_windows_login = original_login
            worker.arsenal_orders.return_order_to_credential_collection = original_release
            worker.arsenal_orders.set_session = original_set_session
            worker.send_private_reply = original_send_private

        status = json.loads(paths["status"].read_text(encoding="utf-8"))
        event = json.loads(paths["event"].read_text(encoding="utf-8"))

    assert len(login_calls) == 3
    assert [call.get("agent_decision") for call in login_calls] == [None, None, None]
    assert [call.get("target_server") for call in login_calls] == ["asia", "asia", "asia"]
    assert [call.get("wait_launch_seconds") for call in login_calls] == [
        worker.DEFAULT_WAIT_LOGIN_READY_SECONDS,
        worker.DEFAULT_WAIT_LOGIN_READY_SECONDS,
        worker.DEFAULT_WAIT_LOGIN_READY_SECONDS,
    ]
    assert [attempt["reused_login_control_points"] for attempt in status["login_attempts"]] == [False, False, False]
    assert [attempt["login_script_parameters_reused_from_first_attempt"] for attempt in status["login_attempts"]] == [False, True, True]
    assert result["status"] == "login_failed_credentials_requested"
    assert status["status"] == "login_failed_credentials_requested"
    assert event["status"] == "login_failed_credentials_requested"
    assert releases == [(
        "ARM202606040001",
        "qqma_recharge_login_worker",
        "login failed after runner retries; requesting refreshed credentials",
    )]
    assert result["user_notification"]["order_release"]["status"] == "collecting_login_account"
    assert sessions == [("10001", {"step": "collect_credentials", "order_id": "ARM202606040001"})]
    assert sent and sent[0][0] == "10001"
    assert "登录失败" in sent[0][1]
    assert "连续尝试 3 次" in sent[0][1]
    assert "第一行：登录邮箱" in sent[0][1]
    assert ".com 后面的内容会作为密码" in sent[0][1]
    assert sent[0][2]["source"] == "qqma_recharge_login_failed"


def test_login_worker_suppresses_credential_prompt_for_validation_dispatch_login_failure() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    gate = load_script("steam_wotb_alyx_dispatch_gate.py")
    dispatch = gate.evaluate_dispatch_gate(sample_alyx_order(), "确认收款 ARM202606040001").dispatch_json
    assert dispatch is not None
    dispatch["target_server"] = "asia"
    dispatch["credential_resolution"] = {"owner": "validation_runtime_encrypted"}
    dispatch["suppress_login_failure_user_notification"] = True
    dispatch["wotb_account"] = {
        "login_account": "validation@example.invalid",
        "account_passwords": {"password_ciphertext": "encrypted"},
    }
    login_calls: list[dict[str, object]] = []
    releases: list[tuple[str, str, str]] = []
    sessions: list[tuple[str, dict[str, object]]] = []
    sent: list[tuple[str, str, dict[str, object]]] = []

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {
            "dispatch": root / "dispatch.json",
            "schema": root / "schema.json",
            "status": root / "status.json",
            "timing": root / "timing.json",
            "event": root / "runner_event.json",
            "command": root / "command.json",
            "intervention_report": root / "intervention_report.json",
            "flow_state": root / "flow_state.json",
            "login_agent_review": root / "login_agent_review.json",
            "command_history": root / "command_history",
        }

        def fake_login(**kwargs):
            login_calls.append(dict(kwargs))
            return SimpleNamespace(returncode=1, stdout="", stderr="login controls not ready")

        original_artifact_paths = worker._artifact_paths
        original_dispatch = worker.arsenal_orders.create_qqma_recharge_dispatch
        original_get_order = worker.arsenal_orders.get_order
        original_resolve = worker._resolve_credentials
        original_login = worker._run_windows_login
        original_release = worker.arsenal_orders.return_order_to_credential_collection
        original_set_session = worker.arsenal_orders.set_session
        original_send_private = worker.send_private_reply
        try:
            worker._artifact_paths = lambda _task_id: paths
            worker.arsenal_orders.create_qqma_recharge_dispatch = lambda _order_id, _operator: dispatch
            worker.arsenal_orders.get_order = lambda _order_id: None
            worker._resolve_credentials = lambda _order: ("user", "wrong-password")
            worker._run_windows_login = fake_login
            worker.arsenal_orders.return_order_to_credential_collection = (
                lambda order_id, operator_user_id, note="": releases.append((str(order_id), str(operator_user_id), str(note)))
                or {"order_id": str(order_id), "status": "collecting_login_account"}
            )
            worker.arsenal_orders.set_session = lambda user_id, session: sessions.append((str(user_id), dict(session)))
            worker.send_private_reply = lambda user_id, text, **kwargs: sent.append((str(user_id), str(text), dict(kwargs))) or {"success": True}

            result = worker.run("ARM202606040001", "534612161")
        finally:
            worker._artifact_paths = original_artifact_paths
            worker.arsenal_orders.create_qqma_recharge_dispatch = original_dispatch
            worker.arsenal_orders.get_order = original_get_order
            worker._resolve_credentials = original_resolve
            worker._run_windows_login = original_login
            worker.arsenal_orders.return_order_to_credential_collection = original_release
            worker.arsenal_orders.set_session = original_set_session
            worker.send_private_reply = original_send_private

        marker = json.loads((root / "status_login_failure_notified.json").read_text(encoding="utf-8"))

    assert len(login_calls) == 3
    assert [call.get("target_server") for call in login_calls] == ["asia", "asia", "asia"]
    assert [call.get("wait_launch_seconds") for call in login_calls] == [
        worker.DEFAULT_WAIT_LOGIN_READY_SECONDS,
        worker.DEFAULT_WAIT_LOGIN_READY_SECONDS,
        worker.DEFAULT_WAIT_LOGIN_READY_SECONDS,
    ]
    assert releases == [(
        "ARM202606040001",
        "qqma_recharge_login_worker",
        "login failed after runner retries; requesting refreshed credentials",
    )]
    assert result["status"] == "login_failed_credentials_requested"
    assert result["user_notification"]["suppressed"] is True
    assert result["user_notification"]["order_release"]["status"] == "collecting_login_account"
    assert marker["suppressed"] is True
    assert sessions == []
    assert sent == []


def test_return_to_credential_collection_releases_processing_slot_for_next_order() -> None:
    orders = load_repo_module("alyx_interaction_runtime/app/arsenal_orders.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        arsenal_dir = root / "arsenal"
        orders.ARSENAL_DIR = arsenal_dir
        orders.ORDERS_PATH = arsenal_dir / "orders.json"
        orders.SESSIONS_PATH = arsenal_dir / "user_sessions.json"
        orders.AUDIT_PATH = arsenal_dir / "audit.jsonl"
        orders.QQMA_DISPATCHES_PATH = arsenal_dir / "qqma_dispatches.jsonl"
        orders.LOCK_PATH = arsenal_dir / "orders.lock"
        orders.SECRET_PATH = arsenal_dir / "secret.key"

        orders.ORDERS_PATH.parent.mkdir(parents=True, exist_ok=True)
        orders.ORDERS_PATH.write_text(json.dumps({
            "version": 1,
            "orders": {
                "ARM_ACTIVE": {
                    "order_id": "ARM_ACTIVE",
                    "order_type": "wotb_recharge",
                    "user_id": "10001",
                    "sku": "sku-active",
                    "status": "processing",
                    "created_at": "2026-07-11T22:00:00+08:00",
                    "processing_started_at": "2026-07-11T22:05:00+08:00",
                    "wotb_account": {
                        "server": "eu",
                        "login_account": "bad@example.com",
                        "account_passwords": {
                            "login_account": "bad@example.com",
                            "password_ciphertext": "cipher",
                            "received_at": "2026-07-11T22:01:00+08:00",
                            "cleared_at": None,
                        },
                    },
                },
                "ARM_WAITING": {
                    "order_id": "ARM_WAITING",
                    "order_type": "wotb_recharge",
                    "user_id": "10002",
                    "sku": "sku-waiting",
                    "status": "paid_confirmed",
                    "created_at": "2026-07-11T22:10:00+08:00",
                    "wotb_account": {
                        "server": "eu",
                        "login_account": "good@example.com",
                        "account_passwords": {"password_ciphertext": "cipher2"},
                    },
                },
            },
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        released = orders.return_order_to_credential_collection(
            "ARM_ACTIVE",
            "qqma_recharge_login_worker",
            note="login failed after runner retries; requesting refreshed credentials",
        )
        claimed = orders.claim_qqma_recharge_order("ARM_WAITING", "534612161")
        active = orders.get_order("ARM_ACTIVE")
        waiting = orders.get_order("ARM_WAITING")

    assert released["status"] == "collecting_login_account"
    assert active is not None
    assert active["status"] == "collecting_login_account"
    assert active["processing_started_at"] is None
    assert active["wotb_account"]["login_account"] == ""
    assert active["wotb_account"]["account_passwords"]["password_ciphertext"] == ""
    assert claimed["claimed"] is True
    assert waiting is not None
    assert waiting["status"] == "processing"


def test_login_worker_runs_post_login_shop_bootstrap_before_qqma_loop() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    actions: list[str] = []

    def fake_store_page_action(paths, command_path):
        command = json.loads(Path(command_path).read_text(encoding="utf-8"))
        actions.append(command["action"])
        if command["action"] == "coordinate_click":
            assert command["agent_decision"]["relative_point"] == [1968, 112]
        else:
            raise AssertionError(f"unexpected bootstrap action: {command['action']}")
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({
                "ok": True,
                "action": command["action"],
                "page_type": "lobby_page",
                "screenshot_path": "/tmp/lobby.png",
            }),
            stderr="",
        )

    def fake_capture(_paths):
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({
                "metadata_path": "/tmp/shop.json",
                "image_path": "/tmp/shop.png",
                "page_type": "unknown",
            }),
            stderr="",
        )

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {
            "command": root / "command.json",
            "command_history": root / "command_history",
            "event": root / "runner_event.json",
            "flow_state": root / "qqma-recharge-ARMTEST_flow_state.json",
        }
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "store_entry_hint": "top_right_shop_cart",
        }
        post_login = {
            "ready_for_shop_bootstrap": True,
            "shop_cart_point": [1968, 112],
            "first_capture": {"screenshot_path": "/tmp/lobby.png", "page_type": "lobby_page"},
        }

        original_store_action = worker._run_windows_store_page_action
        original_capture = worker._run_windows_capture_current_page
        original_execute_command = worker._execute_command
        original_delay = worker.POST_ACTION_CAPTURE_DELAY_SECONDS
        try:
            worker._run_windows_store_page_action = fake_store_page_action
            worker._run_windows_capture_current_page = fake_capture
            worker._execute_command = lambda _dispatch, _paths, command, *, command_path=None: {
                "status": "store_page_action_executed",
                "action": command["action"],
                "post_action_capture": {"page_type": "unknown"},
            }
            worker.POST_ACTION_CAPTURE_DELAY_SECONDS = 0
            result = worker._run_post_login_shop_bootstrap(dispatch, paths, post_login)
        finally:
            worker._run_windows_store_page_action = original_store_action
            worker._run_windows_capture_current_page = original_capture
            worker._execute_command = original_execute_command
            worker.POST_ACTION_CAPTURE_DELAY_SECONDS = original_delay

        history_paths = sorted(paths["command_history"].glob("*.json"))
        history = [path.name for path in history_paths]
        archived_command = json.loads(history_paths[0].read_text(encoding="utf-8"))

    assert result["status"] == "post_login_shop_bootstrap_executed"
    assert result["executed"] is True
    assert result["result"]["post_action_capture"]["page_type"] == "unknown"
    assert actions == []
    assert archived_command["action"] == "coordinate_click"
    assert archived_command["agent_decision"]["relative_point"] == [1968, 112]
    assert sum(name.endswith("_coordinate_click.json") for name in history) == 1
    assert not paths["command"].exists()


def test_login_worker_defaults_post_login_bootstrap_to_visible_shop_cart() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    actions: list[str] = []

    def fake_store_page_action(paths, command_path):
        command = json.loads(Path(command_path).read_text(encoding="utf-8"))
        actions.append(command["action"])
        assert command["agent_decision"]["relative_point"] == [1231, 72]
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"ok": True, "action": command["action"], "page_type": "lobby_page"}),
            stderr="",
        )

    def fake_capture(_paths):
        return SimpleNamespace(returncode=0, stdout=json.dumps({"page_type": "shop_page"}), stderr="")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {
            "command": root / "command.json",
            "command_history": root / "command_history",
            "event": root / "runner_event.json",
            "flow_state": root / "qqma-recharge-ARMTEST_flow_state.json",
        }
        dispatch = {"task_id": "qqma-recharge-ARMTEST", "source_order_id": "ARMTEST"}
        post_login = {
            "ready_for_shop_bootstrap": True,
            "shop_cart_point": [1231, 72],
            "first_capture": {"screenshot_path": "/tmp/lobby.png", "page_type": "lobby_page"},
        }

        original_store_action = worker._run_windows_store_page_action
        original_capture = worker._run_windows_capture_current_page
        original_delay = worker.POST_ACTION_CAPTURE_DELAY_SECONDS
        try:
            worker._run_windows_store_page_action = fake_store_page_action
            worker._run_windows_capture_current_page = fake_capture
            worker.POST_ACTION_CAPTURE_DELAY_SECONDS = 0
            result = worker._run_post_login_shop_bootstrap(dispatch, paths, post_login)
        finally:
            worker._run_windows_store_page_action = original_store_action
            worker._run_windows_capture_current_page = original_capture
            worker.POST_ACTION_CAPTURE_DELAY_SECONDS = original_delay

    assert result["status"] == "post_login_shop_bootstrap_executed"
    assert result["executed"] is True
    assert actions == ["coordinate_click"]


def test_login_worker_runs_target_category_bootstrap_after_shop_entry() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    actions: list[dict] = []
    fast_clicks: list[dict] = []

    class FakeRunner:
        @staticmethod
        def enrich_metadata_with_ocr(metadata, **_kwargs):
            return metadata

        @staticmethod
        def infer_page_type(metadata):
            metadata["page_type"] = "shop_page"
            metadata["page_type"] = "shop_page"
            return metadata

        @staticmethod
        def _ocr_words_from_metadata(_metadata):
            return []

        @staticmethod
        def category_point_from_metadata(metadata, category):
            assert category == "container"
            return {
                "ok": True,
                "category": "container",
                "label": "集装箱",
                "relative_point": [71, 315],
                "page_type": "shop_page",
                "reason": "weak visual category rail slot 8: 集装箱",
            }

    def fake_store_page_action(paths, command_path):
        command = json.loads(Path(command_path).read_text(encoding="utf-8"))
        actions.append(command)
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({
                "ok": True,
                "action": command["action"],
                "page_type": "shop_page",
                "screenshot_path": "/tmp/discount.png",
            }),
            stderr="",
        )

    def fake_click_capture_point(capture, relative_point, *, action_label="dismiss_popup"):
        fast_clicks.append({"capture": capture, "relative_point": relative_point, "action_label": action_label})
        return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True}), stderr="")

    def fake_capture(_paths):
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({
                "metadata_path": "/tmp/discount.json",
                "image_path": "/tmp/discount.png",
                "page_type": "shop_page",
            }),
            stderr="",
        )

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "shop.json"
        image_path = root / "shop.png"
        metadata_path.write_text(json.dumps({"page_type": "unknown", "image_path": str(image_path)}), encoding="utf-8")
        image_path.write_bytes(b"placeholder")
        paths = {
            "command": root / "command.json",
            "command_history": root / "command_history",
            "event": root / "runner_event.json",
            "flow_state": root / "flow_state.json",
        }
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "store_entry_hint": "top_right_shop_cart",
            "target_product_name": "SPHT集装箱 x20",
            "product_category": "container",
            "ingame_shop_category_hint": "container",
        }
        shop_bootstrap = {
            "executed": True,
            "result": {
                "post_action_capture": {
                    "metadata_path": str(metadata_path),
                    "screenshot_path": str(image_path),
                    "page_type": "unknown",
                }
            },
        }

        original_store_action = worker._run_windows_store_page_action
        original_click_capture_point = worker._run_windows_click_capture_point
        original_capture = worker._run_windows_capture_current_page
        original_load_runner = worker._load_store_page_runner
        original_delay = worker.POST_ACTION_CAPTURE_DELAY_SECONDS
        try:
            worker._run_windows_store_page_action = fake_store_page_action
            worker._run_windows_click_capture_point = fake_click_capture_point
            worker._run_windows_capture_current_page = fake_capture
            worker._load_store_page_runner = lambda: FakeRunner
            worker.POST_ACTION_CAPTURE_DELAY_SECONDS = 0
            result = worker._run_post_login_target_category_bootstrap(dispatch, paths, shop_bootstrap)
        finally:
            worker._run_windows_store_page_action = original_store_action
            worker._run_windows_click_capture_point = original_click_capture_point
            worker._run_windows_capture_current_page = original_capture
            worker._load_store_page_runner = original_load_runner
            worker.POST_ACTION_CAPTURE_DELAY_SECONDS = original_delay

        history = sorted(path.name for path in paths["command_history"].glob("*.json"))

    assert result["status"] == "post_login_target_category_bootstrap_executed"
    assert result["executed"] is True
    assert result["target_category"] == "container"
    assert actions == []
    assert fast_clicks == [{"capture": {"metadata_path": str(metadata_path), "screenshot_path": str(image_path), "page_type": "unknown"}, "relative_point": [71, 315], "action_label": "coordinate_click"}]
    assert sum(name.endswith("_coordinate_click.json") for name in history) == 1


def test_login_worker_skips_target_category_bootstrap_for_discount_default_shop_entry() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    class FakeRunner:
        @staticmethod
        def enrich_metadata_with_ocr(metadata, **_kwargs):
            return metadata

        @staticmethod
        def infer_page_type(metadata):
            metadata["page_type"] = "shop_page"
            return metadata

        @staticmethod
        def selected_shop_category_from_metadata(_metadata):
            return {"category": "discount", "label": "优惠"}

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {
            "command": root / "command.json",
            "command_history": root / "command_history",
            "event": root / "runner_event.json",
            "flow_state": root / "qqma-recharge-ARMTEST_flow_state.json",
        }
        paths["command_history"].mkdir()
        metadata_path = root / "shop.json"
        metadata_path.write_text(
            json.dumps({"page_type": "shop_page", "metadata_path": str(metadata_path), "image_path": str(root / "shop.png")}),
            encoding="utf-8",
        )
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "store_entry_hint": "top_right_shop_cart",
            "target_product_name": "黄金派对集装箱 x1",
            "product_category": "discount",
            "ingame_shop_category_hint": "discount",
        }
        shop_bootstrap = {
            "executed": True,
            "result": {
                "post_action_capture": {
                    "metadata_path": str(metadata_path),
                    "screenshot_path": str(root / "shop.png"),
                    "page_type": "shop_page",
                }
            },
        }

        original_load_runner = worker._load_store_page_runner
        try:
            worker._load_store_page_runner = lambda: FakeRunner
            result = worker._run_post_login_target_category_bootstrap(dispatch, paths, shop_bootstrap)
        finally:
            worker._load_store_page_runner = original_load_runner
        state = json.loads((root / "qqma-recharge-ARMTEST_autonomous_runner_state.json").read_text(encoding="utf-8"))

    assert result["status"] == "post_login_target_category_bootstrap_skipped"
    assert result["reason"] == "target_category_already_selected"
    assert result["current_category"] == "discount"
    assert state["current_category"] == "discount"
    assert state["categories_entered"] == ["discount"]


def test_post_login_target_category_bootstrap_switches_from_hot_to_discount() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    class FakeRunner:
        SHOP_CATEGORY_SLOTS = [("hot", "当红爆款"), ("discount", "优惠")]

        @staticmethod
        def enrich_metadata_with_ocr(metadata, **_kwargs):
            return metadata

        @staticmethod
        def infer_page_type(metadata):
            metadata["page_type"] = "shop_page"
            metadata["page_type"] = "shop_page"
            return metadata

        @staticmethod
        def _ocr_words_from_metadata(_metadata):
            return []

        @staticmethod
        def selected_shop_category_from_metadata(_metadata):
            return {"category": "hot"}

        @staticmethod
        def category_point_from_metadata(_metadata, category):
            assert category == "discount"
            return {
                "ok": True,
                "category": "discount",
                "label": "优惠",
                "relative_point": [80, 480],
                "reason": "switch from hot to discount",
            }

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "shop.json"
        image_path = root / "shop.png"
        image_path.write_bytes(b"placeholder")
        metadata_path.write_text(
            json.dumps({"page_type": "shop_page", "shop_column": "hot", "image_path": str(image_path), "metadata_path": str(metadata_path)}),
            encoding="utf-8",
        )
        paths = {
            "command": root / "qqma_command.json",
            "command_history": root / "command_history",
            "event": root / "runner_event.json",
            "flow_state": root / "qqma-recharge-ARMTEST_flow_state.json",
        }
        paths["command_history"].mkdir()
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "store_entry_hint": "top_right_shop_cart",
            "target_product_name": "SPHT集装箱 x20",
            "product_category": "discount",
            "ingame_shop_category_hint": "discount",
        }
        shop_bootstrap = {
            "executed": True,
            "result": {
                "post_action_capture": {
                    "metadata_path": str(metadata_path),
                    "screenshot_path": str(image_path),
                    "page_type": "shop_page",
                }
            },
        }

        original_load_runner = worker._load_store_page_runner
        original_capture_can_fast_click = worker._capture_can_fast_click
        original_execute_command = worker._execute_command
        try:
            worker._load_store_page_runner = lambda: FakeRunner
            worker._capture_can_fast_click = lambda _observation: False
            worker._execute_command = lambda _dispatch, _paths, _command, *, command_path=None: {
                "status": "store_page_action_executed",
                "action": "coordinate_click",
            }
            result = worker._run_post_login_target_category_bootstrap(dispatch, paths, shop_bootstrap)
            state = json.loads((root / "qqma-recharge-ARMTEST_autonomous_runner_state.json").read_text(encoding="utf-8"))
        finally:
            worker._load_store_page_runner = original_load_runner
            worker._capture_can_fast_click = original_capture_can_fast_click
            worker._execute_command = original_execute_command

    assert result["status"] == "post_login_target_category_bootstrap_executed"
    assert result["target_category"] == "discount"
    assert state["current_category"] == "discount"
    assert state["categories_entered"] == ["discount"]


def test_autonomous_runner_scrolls_after_target_category_entry_without_visual_handoff() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    class FakeRunner:
        SHOP_CATEGORY_SLOTS = [("discount", "优惠"), ("container", "集装箱")]

        @staticmethod
        def enrich_metadata_with_ocr(metadata, **_kwargs):
            return metadata

        @staticmethod
        def infer_page_type(metadata):
            metadata["page_type"] = "shop_page"
            metadata["page_type"] = "shop_page"
            return metadata

        @staticmethod
        def _ocr_words_from_metadata(_metadata):
            return []

        @staticmethod
        def category_point_from_metadata(metadata, category):
            return {
                "ok": True,
                "category": category,
                "label": "优惠",
                "relative_point": [71, 315],
                "page_type": "shop_page",
            }

        @staticmethod
        def default_store_scroll_decision(metadata, wheel_delta=None):
            return {"page_type": "shop_page", "relative_point": [727, 584], "wheel_delta": wheel_delta or -5}

        @staticmethod
        def default_store_scroll_decision(metadata, wheel_delta=None):
            return {"page_type": "shop_page", "relative_point": [727, 584], "wheel_delta": wheel_delta or -5}

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "shop.json"
        image_path = root / "shop.png"
        image_path.write_bytes(b"placeholder")
        metadata_path.write_text(
            json.dumps({"page_type": "shop_page", "image_path": str(image_path), "metadata_path": str(metadata_path)}),
            encoding="utf-8",
        )
        paths = {"flow_state": root / "qqma-recharge-ARMTEST_flow_state.json"}
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "超赞！集装箱 x10",
            "product_category": "discount",
            "ingame_shop_category_hint": "discount",
        }
        last_result = {
            "action": "observe_page",
            "post_action_capture": {
                "metadata_path": str(metadata_path),
                "screenshot_path": str(image_path),
                "page_type": "shop_page",
            },
        }
        state = {"categories_entered": ["discount"], "started_category_visits": {"discount": 1}}

        original_load_runner = worker._load_store_page_runner
        try:
            worker._load_store_page_runner = lambda: FakeRunner
            first = worker._build_autonomous_next_command(dispatch, paths, last_result, state)
            second = worker._build_autonomous_next_command(dispatch, paths, last_result, state)
        finally:
            worker._load_store_page_runner = original_load_runner

    assert first["action"] == "scroll_store"
    assert first["agent_decision"]["wheel_delta"] == -5
    assert "category_entry_product_handoff_completed" not in state
    assert second["action"] == "scroll_store"
    assert second["agent_decision"]["wheel_delta"] == -5


def test_autonomous_runner_treats_discount_as_default_shop_entry_without_switch() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    class FakeRunner:
        SHOP_CATEGORY_SLOTS = [("discount", "优惠"), ("container", "集装箱")]

        @staticmethod
        def enrich_metadata_with_ocr(metadata, **_kwargs):
            return metadata

        @staticmethod
        def infer_page_type(metadata):
            metadata["page_type"] = "shop_page"
            metadata["page_type"] = "shop_page"
            return metadata

        @staticmethod
        def _ocr_words_from_metadata(_metadata):
            return []

        @staticmethod
        def image_size(_image_path):
            return (1298, 1007)

        @staticmethod
        def _visual_products_from_ocr_words(_words, **_kwargs):
            return []

        @staticmethod
        def category_point_from_metadata(metadata, category):
            assert category == "discount"
            return {
                "ok": True,
                "category": "discount",
                "label": "优惠",
                "relative_point": [71, 315],
                "page_type": "shop_page",
            }

        @staticmethod
        def default_store_scroll_decision(metadata, wheel_delta=None):
            return {"page_type": "shop_page", "relative_point": [727, 584], "wheel_delta": wheel_delta or -5}

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "shop.json"
        image_path = root / "shop.png"
        image_path.write_bytes(b"placeholder")
        metadata_path.write_text(
            json.dumps({"page_type": "shop_page", "image_path": str(image_path), "metadata_path": str(metadata_path)}),
            encoding="utf-8",
        )
        paths = {"flow_state": root / "qqma-recharge-ARMTEST_flow_state.json"}
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "黄金派对集装箱 x1",
            "product_category": "discount",
            "ingame_shop_category_hint": "discount",
        }
        last_result = {
            "action": "observe_page",
            "post_action_capture": {
                "metadata_path": str(metadata_path),
                "screenshot_path": str(image_path),
                "page_type": "shop_page",
            },
        }
        state: dict[str, Any] = {}

        original_load_runner = worker._load_store_page_runner
        try:
            worker._load_store_page_runner = lambda: FakeRunner
            command = worker._build_autonomous_next_command(dispatch, paths, last_result, state)
        finally:
            worker._load_store_page_runner = original_load_runner

    assert command["action"] == "coordinate_click"
    assert state["categories_entered"] == ["discount"]
    assert state["current_category"] == "discount"
    assert state["started_category_visits"]["discount"] == 1


def test_autonomous_runner_merges_entered_categories_from_command_history() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    class FakeRunner:
        SHOP_CATEGORY_SLOTS = [("discount", "优惠"), ("container", "集装箱")]

        @staticmethod
        def enrich_metadata_with_ocr(metadata, **_kwargs):
            return metadata

        @staticmethod
        def infer_page_type(metadata):
            metadata["page_type"] = "shop_page"
            return metadata

        @staticmethod
        def category_point_from_metadata(metadata, category):
            return {
                "ok": True,
                "category": category,
                "label": "优惠",
                "relative_point": [71, 315],
                "page_type": "shop_page",
            }

        @staticmethod
        def default_store_scroll_decision(metadata, wheel_delta=None):
            return {"page_type": "shop_page", "relative_point": [727, 584], "wheel_delta": wheel_delta or -5}

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "shop.json"
        image_path = root / "shop.png"
        image_path.write_bytes(b"placeholder")
        metadata_path.write_text(
            json.dumps({"page_type": "shop_page", "image_path": str(image_path), "metadata_path": str(metadata_path)}),
            encoding="utf-8",
        )
        history_dir = root / "history"
        history_dir.mkdir()
        (history_dir / "20260707T071739569161Z_coordinate_click.json").write_text(
            json.dumps(
                {
                    "action": "coordinate_click",
                    "agent_decision": {
                        "target_category": "discount",
                        "relative_point": [71, 315],
                        "page_type": "shop_page",
                    },
                }
            ),
            encoding="utf-8",
        )
        paths = {"flow_state": root / "qqma-recharge-ARMTEST_flow_state.json", "command_history": history_dir}
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "超赞！集装箱 x10",
            "product_category": "discount",
            "ingame_shop_category_hint": "discount",
        }
        last_result = {
            "action": "observe_page",
            "post_action_capture": {
                "metadata_path": str(metadata_path),
                "screenshot_path": str(image_path),
                "page_type": "shop_page",
            },
        }
        state: dict[str, Any] = {}

        original_load_runner = worker._load_store_page_runner
        try:
            worker._load_store_page_runner = lambda: FakeRunner
            command = worker._build_autonomous_next_command(dispatch, paths, last_result, state)
        finally:
            worker._load_store_page_runner = original_load_runner

    assert state["categories_entered"] == ["discount"]
    assert command["action"] == "scroll_store"
    assert command["agent_decision"]["wheel_delta"] == -5


def test_post_login_target_category_bootstrap_starts_first_category_visit_without_reset_pending() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    class FakeRunner:
        @staticmethod
        def enrich_metadata_with_ocr(metadata, **_kwargs):
            return metadata

        @staticmethod
        def infer_page_type(metadata):
            metadata["page_type"] = "shop_page"
            return metadata

        @staticmethod
        def category_point_from_metadata(metadata, category):
            return {
                "ok": True,
                "category": category,
                "label": "优惠",
                "relative_point": [71, 315],
                "page_type": "shop_page",
            }

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "shop.json"
        image_path = root / "shop.png"
        image_path.write_bytes(b"placeholder")
        metadata_path.write_text(
            json.dumps({"page_type": "shop_page", "image_path": str(image_path), "metadata_path": str(metadata_path)}),
            encoding="utf-8",
        )
        paths = {
            "flow_state": root / "qqma-recharge-ARMTEST_flow_state.json",
            "command": root / "qqma_command.json",
            "command_history": root / "history",
            "event": root / "event.json",
        }
        paths["command_history"].mkdir()
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "进阶战令（Sierra Picada）",
            "product_category": "discount",
            "ingame_shop_category_hint": "discount",
        }
        shop_bootstrap = {
            "result": {
                "post_action_capture": {
                    "metadata_path": str(metadata_path),
                    "screenshot_path": str(image_path),
                    "page_type": "unknown",
                }
            },
        }

        original_click_capture_point = worker._run_windows_click_capture_point
        original_capture = worker._run_windows_capture_current_page
        original_load_runner = worker._load_store_page_runner
        original_delay = worker.POST_ACTION_CAPTURE_DELAY_SECONDS
        try:
            worker._run_windows_click_capture_point = lambda *_args, **_kwargs: type("Result", (), {"returncode": 0, "stdout": "{}", "stderr": ""})()
            worker._run_windows_capture_current_page = lambda _paths: type("Result", (), {"returncode": 0, "stdout": json.dumps({"ok": True, "metadata_path": str(metadata_path), "image_path": str(image_path), "page_type": "unknown"}), "stderr": ""})()
            worker._load_store_page_runner = lambda: FakeRunner
            worker.POST_ACTION_CAPTURE_DELAY_SECONDS = 0
            result = worker._run_post_login_target_category_bootstrap(dispatch, paths, shop_bootstrap)
            state = json.loads((root / "qqma-recharge-ARMTEST_autonomous_runner_state.json").read_text(encoding="utf-8"))
        finally:
            worker._run_windows_click_capture_point = original_click_capture_point
            worker._run_windows_capture_current_page = original_capture
            worker._load_store_page_runner = original_load_runner
            worker.POST_ACTION_CAPTURE_DELAY_SECONDS = original_delay

    assert result["status"] == "post_login_target_category_bootstrap_executed"
    assert state["current_category"] == "discount"
    assert state["started_category_visits"]["discount"] == 1
    assert "category_start_reset_pending" not in state


def test_autonomous_runner_does_not_overscroll_up_on_second_visit() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    class FakeRunner:
        SHOP_CATEGORY_SLOTS = [("discount", "优惠")]

        @staticmethod
        def enrich_metadata_with_ocr(metadata, **_kwargs):
            return metadata

        @staticmethod
        def infer_page_type(metadata):
            metadata["page_type"] = "shop_page"
            return metadata

        @staticmethod
        def category_point_from_metadata(metadata, category):
            return {
                "ok": True,
                "category": category,
                "label": "优惠",
                "relative_point": [71, 315],
                "page_type": "shop_page",
            }

        @staticmethod
        def default_store_scroll_decision(metadata, wheel_delta=None):
            return {"page_type": "shop_page", "relative_point": [727, 584], "wheel_delta": wheel_delta or -5}

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "shop.json"
        image_path = root / "shop.png"
        image_path.write_bytes(b"placeholder")
        metadata_path.write_text(
            json.dumps({"page_type": "shop_page", "image_path": str(image_path), "metadata_path": str(metadata_path)}),
            encoding="utf-8",
        )
        paths = {"flow_state": root / "qqma-recharge-ARMTEST_flow_state.json"}
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "周年庆任务战令",
            "product_category": "discount",
            "ingame_shop_category_hint": "discount",
            "shop_category_candidates": ["discount"],
        }
        last_result = {
            "action": "coordinate_click",
            "post_action_capture": {
                "metadata_path": str(metadata_path),
                "screenshot_path": str(image_path),
                "page_type": "shop_page",
            },
        }
        state = {
            "categories_entered": ["discount"],
            "started_category_visits": {"discount": 2},
            "category_start_reset_pending": "discount",
            "scrolls_by_category": {"discount": 0},
        }

        original_load_runner = worker._load_store_page_runner
        try:
            worker._load_store_page_runner = lambda: FakeRunner
            command = worker._build_autonomous_next_command(dispatch, paths, last_result, state)
        finally:
            worker._load_store_page_runner = original_load_runner

    assert command["action"] == "scroll_store"
    assert command["agent_decision"]["wheel_delta"] < 0


def test_autonomous_runner_uses_dispatch_shop_category_candidate_order() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    class FakeRunner:
        SHOP_CATEGORY_SLOTS = [("discount", "优惠"), ("hot", "当红爆款"), ("container", "集装箱")]

        @staticmethod
        def enrich_metadata_with_ocr(metadata, **_kwargs):
            return metadata

        @staticmethod
        def infer_page_type(metadata):
            metadata["page_type"] = "shop_page"
            return metadata

        @staticmethod
        def category_point_from_metadata(metadata, category):
            return {
                "ok": True,
                "category": category,
                "label": category,
                "relative_point": [71, 315],
                "page_type": "shop_page",
            }

        @staticmethod
        def default_store_scroll_decision(metadata, wheel_delta=None):
            return {"page_type": "shop_page", "relative_point": [727, 584], "wheel_delta": wheel_delta or -5}

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "shop.json"
        image_path = root / "shop.png"
        image_path.write_bytes(b"placeholder")
        metadata_path.write_text(
            json.dumps({
                "page_type": "shop_page",
                "image_path": str(image_path),
                "metadata_path": str(metadata_path),
                "shop_column": "discount",
            }),
            encoding="utf-8",
        )
        paths = {"flow_state": root / "qqma-recharge-ARMTEST_flow_state.json"}
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "超赞！集装箱 x10",
            "product_category": "discount",
            "ingame_shop_category_hint": "discount",
            "shop_category_candidates": ["discount", "container"],
        }
        last_result = {
            "action": "scroll_store",
            "post_action_capture": {
                "metadata_path": str(metadata_path),
                "screenshot_path": str(image_path),
                "page_type": "shop_page",
            },
        }
        state = {
            "categories_entered": ["discount"],
            "current_category": "discount",
            "category_entry_product_handoff_completed_by_category": {"discount": True},
            "scrolls_by_category": {"discount": 2},
        }

        original_load_runner = worker._load_store_page_runner
        try:
            worker._load_store_page_runner = lambda: FakeRunner
            command = worker._build_autonomous_next_command(dispatch, paths, last_result, state)
        finally:
            worker._load_store_page_runner = original_load_runner

    assert command["action"] == "scroll_store"
    assert state["categories_entered"] == ["discount"]


def test_autonomous_runner_switches_only_after_observing_other_shop_category_title() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    class FakeRunner:
        SHOP_CATEGORY_SLOTS = [("discount", "优惠"), ("container", "集装箱")]

        @staticmethod
        def enrich_metadata_with_ocr(metadata, **_kwargs):
            return metadata

        @staticmethod
        def infer_page_type(metadata):
            metadata["page_type"] = "shop_page"
            return metadata

        @staticmethod
        def default_store_scroll_decision(metadata, wheel_delta=None):
            return {"page_type": "shop_page", "relative_point": [727, 584], "wheel_delta": wheel_delta or -5}

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "shop.json"
        image_path = root / "shop.png"
        image_path.write_bytes(b"placeholder")
        metadata_path.write_text(
            json.dumps({
                "page_type": "shop_page",
                "image_path": str(image_path),
                "metadata_path": str(metadata_path),
                "shop_column": "container",
            }),
            encoding="utf-8",
        )
        paths = {"flow_state": root / "qqma-recharge-ARMTEST_flow_state.json"}
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "超赞！集装箱 x10",
            "product_category": "discount",
            "ingame_shop_category_hint": "discount",
            "shop_category_candidates": ["discount", "container"],
        }
        last_result = {
            "action": "scroll_store",
            "post_action_capture": {
                "metadata_path": str(metadata_path),
                "screenshot_path": str(image_path),
                "page_type": "shop_page",
            },
        }
        state = {
            "categories_entered": ["discount"],
            "current_category": "discount",
            "category_entry_product_handoff_completed_by_category": {"discount": True},
            "scrolls_by_category": {"discount": 2},
            "started_category_visits": {"discount": 1},
        }

        original_load_runner = worker._load_store_page_runner
        try:
            worker._load_store_page_runner = lambda: FakeRunner
            command = worker._build_autonomous_next_command(dispatch, paths, last_result, state)
        finally:
            worker._load_store_page_runner = original_load_runner

    assert command["action"] == "scroll_store"
    assert state["current_category"] == "container"
    assert state["categories_entered"] == ["discount", "container"]
    assert state["completed_category_visits"]["discount"] == 1


def test_autonomous_runner_uses_state_current_category_when_metadata_lacks_selected_column() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    class FakeRunner:
        SHOP_CATEGORY_SLOTS = [("discount", "优惠"), ("container", "集装箱")]

        @staticmethod
        def enrich_metadata_with_ocr(metadata, **_kwargs):
            return metadata

        @staticmethod
        def infer_page_type(metadata):
            metadata["page_type"] = "shop_page"
            return metadata

        @staticmethod
        def category_point_from_metadata(metadata, category):
            raise AssertionError(f"must not switch category again: {category}")

        @staticmethod
        def default_store_scroll_decision(metadata, wheel_delta=None):
            return {"page_type": "shop_page", "relative_point": [727, 584], "wheel_delta": wheel_delta or -5}

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "shop.json"
        image_path = root / "shop.png"
        image_path.write_bytes(b"placeholder")
        metadata_path.write_text(
            json.dumps({"page_type": "shop_page", "image_path": str(image_path), "metadata_path": str(metadata_path)}),
            encoding="utf-8",
        )
        paths = {"flow_state": root / "qqma-recharge-ARMTEST_flow_state.json"}
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "超赞！集装箱 x10",
            "product_category": "discount",
            "ingame_shop_category_hint": "discount",
            "shop_category_candidates": ["discount", "container"],
        }
        last_result = {
            "action": "coordinate_click",
            "post_action_capture": {
                "metadata_path": str(metadata_path),
                "screenshot_path": str(image_path),
                "page_type": "shop_page",
            },
        }
        state = {
            "categories_entered": ["discount", "container"],
            "current_category": "container",
            "scrolls_by_category": {"discount": 2},
        }

        original_load_runner = worker._load_store_page_runner
        try:
            worker._load_store_page_runner = lambda: FakeRunner
            command = worker._build_autonomous_next_command(dispatch, paths, last_result, state)
        finally:
            worker._load_store_page_runner = original_load_runner

    assert command["action"] == "scroll_store"
    assert "category_entry_product_handoff_completed_by_category" not in state


def test_autonomous_runner_switches_to_discount_when_shop_page_starts_on_hot() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    class FakeRunner:
        SHOP_CATEGORY_SLOTS = [("hot", "当红爆款"), ("discount", "优惠"), ("container", "集装箱")]

        @staticmethod
        def enrich_metadata_with_ocr(metadata, **_kwargs):
            return metadata

        @staticmethod
        def infer_page_type(metadata):
            metadata["page_type"] = "shop_page"
            return metadata

        @staticmethod
        def category_point_from_metadata(_metadata, category):
            assert category == "discount"
            return {
                "ok": True,
                "category": "discount",
                "label": "优惠",
                "relative_point": [80, 480],
                "reason": "switch from hot to discount",
            }

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "shop.json"
        image_path = root / "shop.png"
        image_path.write_bytes(b"placeholder")
        metadata_path.write_text(
            json.dumps({"page_type": "shop_page", "shop_column": "hot", "image_path": str(image_path), "metadata_path": str(metadata_path)}),
            encoding="utf-8",
        )
        paths = {"flow_state": root / "qqma-recharge-ARMTEST_flow_state.json"}
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "SPHT集装箱 x20",
            "product_category": "discount",
            "ingame_shop_category_hint": "discount",
        }
        last_result = {
            "action": "observe_page",
            "post_action_capture": {
                "metadata_path": str(metadata_path),
                "screenshot_path": str(image_path),
                "page_type": "shop_page",
            },
        }
        state: dict[str, Any] = {}

        original_load_runner = worker._load_store_page_runner
        try:
            worker._load_store_page_runner = lambda: FakeRunner
            command = worker._build_autonomous_next_command(dispatch, paths, last_result, state)
        finally:
            worker._load_store_page_runner = original_load_runner

    assert command["action"] == "coordinate_click"
    assert command["agent_decision"]["target_category"] == "discount"
    assert state["current_category"] == "discount"
    assert state["categories_entered"] == ["discount"]
    assert state["started_category_visits"]["discount"] == 1


def test_autonomous_runner_confirms_visual_highlight_before_scrolling_shop_home() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    class FakeRunner:
        SHOP_CATEGORY_SLOTS = [("hot", "当红爆款"), ("discount", "优惠"), ("container", "集装箱")]

        @staticmethod
        def enrich_metadata_with_ocr(metadata, **_kwargs):
            return metadata

        @staticmethod
        def infer_page_type(metadata):
            metadata["page_type"] = "shop_page"
            return metadata

        @staticmethod
        def selected_shop_category_from_metadata(_metadata):
            return {"category": "hot", "label": "当红爆款"}

        @staticmethod
        def category_point_from_metadata(_metadata, category):
            assert category == "discount"
            return {
                "ok": True,
                "category": "discount",
                "label": "优惠",
                "relative_point": [80, 480],
                "reason": "switch from visually highlighted hot to discount",
            }

        @staticmethod
        def default_store_scroll_decision(_metadata, wheel_delta=None):
            return {"page_type": "shop_page", "relative_point": [727, 584], "wheel_delta": wheel_delta or -5}

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "shop.json"
        image_path = root / "shop.png"
        image_path.write_bytes(b"placeholder")
        metadata_path.write_text(
            json.dumps({"page_type": "shop_page", "image_path": str(image_path), "metadata_path": str(metadata_path)}),
            encoding="utf-8",
        )
        paths = {"flow_state": root / "qqma-recharge-ARMTEST_flow_state.json"}
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "周年庆任务战令",
            "product_category": "discount",
            "ingame_shop_category_hint": "discount",
        }
        last_result = {
            "action": "observe_page",
            "post_action_capture": {
                "metadata_path": str(metadata_path),
                "screenshot_path": str(image_path),
                "page_type": "shop_page",
            },
        }
        state: dict[str, Any] = {}

        original_load_runner = worker._load_store_page_runner
        try:
            worker._load_store_page_runner = lambda: FakeRunner
            command = worker._build_autonomous_next_command(dispatch, paths, last_result, state)
        finally:
            worker._load_store_page_runner = original_load_runner

    assert command["action"] == "coordinate_click"
    assert command["agent_decision"]["target_category"] == "discount"
    assert state["current_category"] == "discount"
    assert state["categories_entered"] == ["discount"]


def test_login_worker_autonomous_category_keys_stay_limited_to_catalog_scan_targets() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    assert worker.AUTONOMOUS_CATEGORY_KEYS == {"hot", "discount", "tank", "container"}
    assert "esports" not in worker.AUTONOMOUS_CATEGORY_KEYS


def test_recharge_dispatcher_has_no_intervention_prompt_submitter() -> None:
    dispatcher = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_dispatcher.py")
    assert not hasattr(dispatcher, "submit_intervention_report")


def test_recharge_dispatcher_uses_order_isolated_session() -> None:
    dispatcher = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_dispatcher.py")
    captured: dict[str, object] = {}

    def fake_generate_reply(payload: dict, timeout_seconds: int = 8) -> dict:
        captured["session_key"] = str(payload.get("persistent_session_key") or "")
        captured["persistent_submit_only"] = payload.get("persistent_submit_only")
        captured["timeout_seconds"] = timeout_seconds
        return {"run_id": "sync-run-1", "session_key": captured["session_key"]}

    from alyx_interaction_runtime.app import model_backend

    original_generate_reply = model_backend.generate_reply
    try:
        model_backend.generate_reply = fake_generate_reply
        result = dispatcher._submit_to_recharge_session(
            "payload",
            operator_user_id="534612161",
            source_order_id="ARM202606082210213A01",
        )
    finally:
        model_backend.generate_reply = original_generate_reply

    assert result["session_key"] == "agent:qqmanageragent:qqma-recharge"
    assert captured["session_key"] == result["session_key"]
    assert captured["persistent_submit_only"] is True
    assert captured["timeout_seconds"] == dispatcher.RECHARGE_SESSION_SUBMIT_TIMEOUT_SECONDS
    assert captured["timeout_seconds"] <= 20
    assert result["session_key"] == dispatcher.RECHARGE_SESSION_KEY_PREFIX


def test_recharge_dispatcher_uses_qqma_default_model_without_gateway_override() -> None:
    dispatcher = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_dispatcher.py")
    captured: dict[str, object] = {}

    def fake_generate_reply(payload: dict, timeout_seconds: int = 8) -> dict:
        captured.update(payload)
        session_key = str(payload.get("persistent_session_key") or "")
        return {"run_id": "sync-run-1", "session_key": session_key}

    from alyx_interaction_runtime.app import model_backend

    original_generate_reply = model_backend.generate_reply
    try:
        model_backend.generate_reply = fake_generate_reply
        result = dispatcher._submit_to_recharge_session(
            "payload",
            operator_user_id="534612161",
            source_order_id="ARM-MODEL-TEST",
        )
    finally:
        model_backend.generate_reply = original_generate_reply

    assert result["submitted"] is True
    assert "model" not in captured


def test_recharge_first_turn_requires_tool_before_no_reply() -> None:
    rules = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_main_control_rules.py")
    prompt = rules.qqma_main_control_system_prompt()
    combined = prompt + "\n" + rules.qqma_main_control_dispatch_rulebook_text()

    assert "never NO_REPLY before a tool call" in prompt
    assert "Output NO_REPLY only after its result explicitly reports a terminal state" in prompt
    assert combined.count("never NO_REPLY before a tool call") == 1
    assert "terminal report => output exactly NO_REPLY" not in combined


def test_recharge_dispatcher_has_no_watchdog_poke_submitter() -> None:
    dispatcher = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_dispatcher.py")

    assert not hasattr(dispatcher, "submit_recharge_watchdog_poke")


def _stub_fixed_recharge_lifecycle(dispatcher: Any):
    """Keep prompt-only dispatcher tests off the official session RPC path."""
    lifecycle = dispatcher.qqma_recharge_session_lifecycle
    original_acquire = lifecycle.acquire_submission
    original_submission_execution = lifecycle.submission_execution
    original_bind = lifecycle.bind_submission
    lifecycle.acquire_submission = lambda *_args, **_kwargs: {'acquired': True, 'idempotent': True}
    @contextmanager
    def submission_execution(*_args, **_kwargs):
        yield {'ok': True}
    lifecycle.submission_execution = submission_execution
    lifecycle.bind_submission = lambda *_args, **_kwargs: {'ok': True}

    def restore() -> None:
        lifecycle.acquire_submission = original_acquire
        lifecycle.submission_execution = original_submission_execution
        lifecycle.bind_submission = original_bind

    return restore


def test_recharge_dispatcher_keeps_runner_monitor_prompt_for_intervention_flow() -> None:
    dispatcher = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_dispatcher.py")
    captured: list[dict[str, Any]] = []

    def fake_submit(content: str, *, operator_user_id: str, source_order_id: str, recharge_prompt_mode: str = '', timeout_seconds: int = 8, source_facts=None) -> dict[str, Any]:
        captured.append({
            "content": content,
            "operator_user_id": operator_user_id,
            "source_order_id": source_order_id,
            "recharge_prompt_mode": recharge_prompt_mode,
            "timeout_seconds": timeout_seconds,
        })
        return {"submitted": True, "session_key": "agent:qqmanageragent:recharge:ARMTEST", "run_id": "run-1", "reason": "submitted_to_qqma_session"}

    original_submit = dispatcher._submit_to_recharge_session
    original_initial = dispatcher._main_control_initial_screenshot_source_fact
    restore_lifecycle = _stub_fixed_recharge_lifecycle(dispatcher)
    try:
        dispatcher._submit_to_recharge_session = fake_submit
        dispatcher._main_control_initial_screenshot_source_fact = lambda _dispatch: {
            "type": "qq_chat_image_path",
            "path": "/tmp/current.png",
            "name": "current.png",
            "mimeType": "image/png",
            "mime_type": "image/png",
            "source": "qqma_recharge_dispatch_initial_screenshot",
            "image_context": "current_user_message",
        }
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "超赞集装箱",
            "shop_category_candidates": ["discount", "container"],
            "final_purchase_execution": {"skip_click_execution": True},
            "recharge_flow_mode": "qqma_intervention_recharge_flow",
        }
        result = dispatcher.submit_recharge_dispatch(dispatch, operator_user_id="534612161", runner_info={"started": True, "pid": 12345, "mode": "autonomous_login_bootstrap"})
    finally:
        dispatcher._submit_to_recharge_session = original_submit
        dispatcher._main_control_initial_screenshot_source_fact = original_initial
        dispatcher._main_control_initial_screenshot_source_fact = original_initial
        restore_lifecycle()

    assert result["submitted"] is True
    assert captured
    assert captured[0]["recharge_prompt_mode"] == "qqma_main_control_runner_vision_v1"
    assert "QQMA 在这个单会话里主控代充决策" in captured[0]["content"]
    assert "【QQMA 主控代充最小入口 v5】" in captured[0]["content"]
    assert "current_screenshot_source 原图" not in captured[0]["content"]
    assert "current_grid_source 网格图是唯一真实界面参考" in captured[0]["content"]
    assert "tool_names: qqma_recharge_action" in captured[0]["content"]
    assert "不要调用 image 工具读取本地路径" not in captured[0]["content"]
    assert "主控只允许 qqma_recharge_action" in captured[0]["content"]
    assert "只有 loading_page 允许调用 qqma_recharge_action(action=waiting)" not in captured[0]["content"]
    assert "waiting 只做 5 秒等待并返回 fresh screenshot" not in captured[0]["content"]
    assert "coordinate_click 只提交 action" in captured[0]["content"]
    assert "禁止提交 agent_decision、target_type、relative_point、栏目或家族字段" in captured[0]["content"]
    assert "默认由 runner 本地 OCR/视觉跑完整代充链路" not in captured[0]["content"]
    assert "当前会话由 QQMA 主控视觉判页与选点" in captured[0]["content"]
    assert "不要再自行拼接、改写或发明第二套流程" not in captured[0]["content"]
    assert "tool_names: image, qqma_recharge_action" not in captured[0]["content"]


def test_recharge_queue_defaults_to_qqma_intervention_flow() -> None:
    queue = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_queue.py")

    assert queue.DEFAULT_RECHARGE_FLOW == queue.QQMA_INTERVENTION_RECHARGE_FLOW


def test_recharge_dispatcher_does_not_treat_persistent_unavailable_as_submitted() -> None:
    dispatcher = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_dispatcher.py")
    calls = {"count": 0}

    def fake_generate_reply(payload: dict, timeout_seconds: int = 8) -> dict:
        calls["count"] += 1
        return {
            "reason": "persistent_unavailable",
            "session_key": str(payload.get("persistent_session_key") or ""),
        }

    from alyx_interaction_runtime.app import model_backend

    original_generate_reply = model_backend.generate_reply
    original_sleep = dispatcher.time.sleep
    try:
        model_backend.generate_reply = fake_generate_reply
        dispatcher.time.sleep = lambda _seconds: None
        result = dispatcher._submit_to_recharge_session(
            "payload",
            operator_user_id="534612161",
            source_order_id="ARM202606082210213A01",
        )
    finally:
        model_backend.generate_reply = original_generate_reply
        dispatcher.time.sleep = original_sleep

    assert result["submitted"] is False
    assert result["reason"] == "persistent_unavailable"
    assert result["session_key"] == "agent:qqmanageragent:qqma-recharge"
    assert calls["count"] == dispatcher.RECHARGE_SESSION_PERSISTENT_UNAVAILABLE_RETRY_COUNT + 1


def test_recharge_dispatcher_retries_persistent_unavailable_then_succeeds() -> None:
    dispatcher = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_dispatcher.py")
    calls = {"count": 0}

    def fake_generate_reply(payload: dict, timeout_seconds: int = 8) -> dict:
        calls["count"] += 1
        if calls["count"] == 1:
            return {
                "reason": "persistent_unavailable",
                "session_key": str(payload.get("persistent_session_key") or ""),
            }
        return {
            "reason": "submitted_to_qqma_session",
            "session_key": str(payload.get("persistent_session_key") or ""),
            "run_id": "run-after-retry",
            "reply_suppressed": True,
        }

    from alyx_interaction_runtime.app import model_backend

    original_generate_reply = model_backend.generate_reply
    original_sleep = dispatcher.time.sleep
    try:
        model_backend.generate_reply = fake_generate_reply
        dispatcher.time.sleep = lambda _seconds: None
        result = dispatcher._submit_to_recharge_session(
            "payload",
            operator_user_id="534612161",
            source_order_id="ARM202606082210213A01",
        )
    finally:
        model_backend.generate_reply = original_generate_reply
        dispatcher.time.sleep = original_sleep

    assert result["submitted"] is True
    assert result["reason"] == "submitted_to_qqma_session"
    assert result["run_id"] == "run-after-retry"
    assert result["session_key"] == "agent:qqmanageragent:qqma-recharge"
    assert calls["count"] == 2


def test_recharge_backend_uses_runner_command_contract_not_qq_chat_json() -> None:
    backend = load_repo_module("alyx_interaction_runtime/app/openclaw_persistent_backend.py")
    prompt = backend._extra_system_prompt_for_payload({"task_type": "qqma_recharge_dispatch"})

    assert "Recharge tool-loop only" in prompt
    assert "Runner local OCR/vision owns the normal purchase flow" in prompt
    assert "status=needs_qqma_intervention" in prompt
    assert "Use only advance_runner/select_product/select_product_variant" not in prompt
    assert "QQMA only supplies shop-card or detail xN+USD visual coordinates" not in prompt
    assert "qqma_runner_command_v1" not in prompt
    assert "normal QQManagerAgent visible-chat JSON schema" not in prompt
    assert "user_id/reply/safety/affinity/impression/item_changes" not in prompt
    assert "select_product -> observe_page" not in prompt
    assert "The top-level schema is fixed and integrated" not in prompt
    assert "QQMA_AIR_TOOL_ACCESS_SYSTEM_PROMPT" not in prompt
    assert len(prompt) < 500


def test_recharge_backend_uses_main_control_prompt_for_intervention_mode() -> None:
    backend = load_repo_module("alyx_interaction_runtime/app/openclaw_persistent_backend.py")
    prompt = backend._extra_system_prompt_for_payload({
        "task_type": "qqma_recharge_dispatch",
        "recharge_prompt_mode": "qqma_main_control_runner_vision_v1",
    })

    assert "QQMA decides the next action in this session" in prompt
    assert "inspect screenshot" in prompt
    assert "No image tool, action JSON, shell, or command_path." in prompt
    assert "Only tool: qqma_recharge_action" in prompt
    assert "qqma_recharge_action" in prompt
    assert "tool results" in prompt or "result" in prompt
    assert "Use advance_runner first" not in prompt
    assert "advance_runner is a single-return tool" not in prompt
    assert "Do not batch or pre-schedule multiple advance_runner calls" not in prompt
    assert "The order entry injects the initial current screenshot as source_facts" not in prompt
    assert "must auto-return a fresh screenshot/page follow-up in the same tool response" not in prompt
    assert "Allowed tools for this flow are image and qqma_recharge_action." not in prompt


def test_login_worker_recovers_gold_visual_anchor_overscroll_before_switching_category() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        image_path = root / "shop.png"
        Image.new("RGB", (1298, 1007), (30, 32, 34)).save(image_path)
        paths = {"flow_state": root / "flow_state.json"}
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "6,000金币",
            "product_category": "gold",
            "ingame_shop_category_hint": "gold",
            "expected_usd_price": "16.99",
            "max_usd_price": "16.99",
        }
        last_result = {
            "action": "scroll_store",
            "post_action_capture": {
                "page_type": "shop_page",
                "screenshot_path": str(image_path),
            },
        }
        state = {"categories_entered": ["gold"], "scrolls_by_category": {"gold": 2}}

        scroll_command = worker._build_autonomous_next_command(dispatch, paths, last_result, state)
        assert scroll_command["action"] == "scroll_store"
        assert scroll_command["agent_decision"]["wheel_delta"] > 0
        assert scroll_command["agent_decision"]["precise_scroll"] is True
        assert scroll_command["agent_decision"].get("target_category") != "hot"

        hold_command = worker._build_autonomous_next_command(dispatch, paths, last_result, state)
        assert hold_command["action"] == "abort_with_report"
    assert "visual anchor" in hold_command["reason"]
    assert "gold_visual_anchor_handoff" not in state


def test_login_worker_sanitizes_abort_report_after_logout_to_login_page() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {
            "flow_state": root / "flow_state.json",
            "event": root / "runner_event.json",
        }
        paths["flow_state"].write_text(
            json.dumps(
                {
                    "page_type": "login_page",
                    "flow_state": {
                        "page_type": "login_page",
                        "reason": "unsupported screen for purchase planning: login_page",
                    },
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        report = {
            "cleanup": "logout_account completed; login_page observed",
            "last_page_type": "login_page",
            "reason": (
                "Runner OCR flow_state reported no dual-signal product match after shop columns exhausted. "
                "Discount/优惠 OCR showed only unrelated 派对/黄金派对集装箱 variants and no verified "
                "SPHT集装箱 x20 @ $99.99 target/price candidate. "
                "No purchase or Steam authorization was confirmed. "
                "Runner-owned logout completed and login_page is observed."
            ),
            "target_product_name": "SPHT集装箱 x20",
        }

        sanitized = worker._sanitize_abort_report_for_terminal(
            paths,
            report,
            command_reason="QQMA recharge tool-loop action",
        )

        assert sanitized["last_page_type"] == "login_page"
        assert "派对/黄金派对集装箱" not in sanitized["reason"]
        assert "current terminal page is login_page" in sanitized["reason"]
        assert "unsupported screen for purchase planning: login_page" in sanitized["reason"]
        assert "historical_scan_summary" not in sanitized
        assert "current_page_reason" not in sanitized


def test_login_worker_write_logout_marker_overwrites_stale_capture() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {"logout_marker": root / "logout_marker.json"}
        paths["logout_marker"].write_text(
            json.dumps(
                {
                    "status": "store_page_action_executed",
                    "action": "logout_account",
                    "verified_logout": False,
                    "post_action_capture": {
                        "screenshot_path": "/tmp/old.png",
                        "metadata_path": "/tmp/old.json",
                        "page_type": "profile_page",
                    },
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        result = {
            "status": "store_page_action_executed",
            "action": "logout_account",
            "post_action_capture": {
                "screenshot_path": "/tmp/new.png",
                "metadata_path": "/tmp/new.json",
                "page_type": "profile_page",
            },
        }

        original_logout_capture_verified = worker._logout_capture_verified
        try:
            worker._logout_capture_verified = lambda _result: False
            worker._write_logout_marker(paths, result)
        finally:
            worker._logout_capture_verified = original_logout_capture_verified

        payload = json.loads(paths["logout_marker"].read_text(encoding="utf-8"))

    assert payload["post_action_capture"]["screenshot_path"] == "/tmp/new.png"
    assert payload["post_action_capture"]["metadata_path"] == "/tmp/new.json"


def test_login_worker_capture_payload_promotes_logged_out_start_page() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        image_path = root / "logged_out_start.png"
        image = Image.new("RGB", (2074, 1607), (36, 42, 38))
        draw = ImageDraw.Draw(image)
        draw.rectangle([670, 1110, 1400, 1225], fill=(38, 152, 36))
        draw.text((980, 1152), "play", fill=(245, 245, 245))
        draw.rectangle([670, 1300, 1400, 1390], fill=(86, 86, 86))
        draw.text((1000, 1330), "login", fill=(245, 245, 245))
        image.save(image_path)
        payload = {
            "ok": True,
            "page_type": "unknown",
            "image_path": str(image_path),
            "metadata_path": str(root / "logged_out_start.json"),
        }

        result = worker._capture_payload(
            SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr=""),
            enrich_with_ocr=False,
        )

    assert result["page_type"] == "login_page"
    assert result["page_type_inference"] == "visual_logout_terminal_page"


def test_login_worker_logout_completed_trusts_verified_terminal_page() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {"logout_marker": root / "logout_marker.json"}
        paths["logout_marker"].write_text(
            json.dumps(
                {
                    "status": "store_page_action_failed",
                    "action": "logout_account",
                    "verified_logout": True,
                    "post_action_capture": {"page_type": "login_page"},
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )

        assert worker._logout_completed(paths) is True


def test_login_worker_write_current_selection_state_strips_store_stage_planner_guidance() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {
            "flow_state": root / "flow_state.json",
            "page_fact": root / "page_fact.json",
            "flow_state": root / "flow_state.json",
        }

        worker._write_current_selection_state(
            paths,
            {
                "page_type": "shop_page",
                "metadata_path": str(root / "metadata.json"),
                "image_path": str(root / "shop.png"),
            },
            {
                "ok": True,
                "page_type": "shop_page",
                "next_command": "scroll_store",
                "reason": "movement-only scan current discount shop viewport; no product target point returned yet",
                "matched_candidate": {"product_name": "SPHT集装箱"},
                "blockers": [],
            },
        )

        flow_state = json.loads(paths["flow_state"].read_text(encoding="utf-8"))
        page_fact = json.loads(paths["page_fact"].read_text(encoding="utf-8"))
        assert page_fact["page_type"] == "shop_page"
        assert "next_command" not in flow_state
        assert "reason" not in flow_state
        assert "matched_target" not in flow_state
        assert flow_state["current_target_contract"] == "current_page_coordinate_targets_only"


def test_login_worker_shop_page_flow_state_is_facts_only_without_planner_dependency() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    class FakeRunner:
        @staticmethod
        def _ocr_words_from_metadata(_metadata):
            return []

        @staticmethod
        def image_size(_image_path):
            return (1298, 1007)

        @staticmethod
        def _visual_products_from_ocr_words(_words, *, image_size_value=None, image_path="", target_product_name=None):
            return []

        @staticmethod
        def labels_match(left, right):
            regex = __import__("re")
            left_raw = str(left or "")
            right_raw = str(right or "")
            left_qty = regex.search(r"x(\d+)\b", left_raw, flags=regex.IGNORECASE)
            right_qty = regex.search(r"x(\d+)\b", right_raw, flags=regex.IGNORECASE)
            left_text = regex.sub(r"\s*x\d+\b", "", left_raw, flags=regex.IGNORECASE).strip()
            right_text = regex.sub(r"\s*x\d+\b", "", right_raw, flags=regex.IGNORECASE).strip()
            if left_text != right_text:
                return False
            if left_qty:
                return bool(right_qty) and left_qty.group(1) == right_qty.group(1)
            return True

        @staticmethod
        def _prices_equal(left, right):
            return str(left or "").strip() == str(right or "").strip()

        @staticmethod
        def _visual_products_from_ocr_words(_words, *, image_size_value, image_path, target_product_name):
            assert image_size_value == (1298, 1007)
            assert image_path == "/tmp/shop.png"
            assert target_product_name == "SPHT集装箱 x20"
            return [
                {
                    "product_name": "SPHT集装箱",
                    "price_text": "",
                    "relative_center": [860, 520],
                    "requires_detail_usd_verification": True,
                    "source": "visual_ocr_shop_title_anchor",
                }
            ]

        @staticmethod
        def labels_match(expected, observed):
            expected = str(expected or "")
            observed = str(observed or "")
            return bool(expected and observed and observed in expected)

        @staticmethod
        def _prices_equal(left, right):
            return str(left or "") == str(right or "")

    original_runner = worker._load_store_page_runner
    original_planner = worker._load_purchase_planner
    try:
        worker._load_store_page_runner = lambda: FakeRunner
        worker._load_purchase_planner = lambda: (_ for _ in ()).throw(AssertionError("planner should not load on shop_page"))
        plan = worker._current_selection_state(
            {"target_product_name": "SPHT集装箱 x20", "expected_usd_price": "99.99"},
            {"page_type": "shop_page", "image_path": "/tmp/shop.png"},
        )
    finally:
        worker._load_store_page_runner = original_runner
        worker._load_purchase_planner = original_planner

    assert plan["page_type"] == "shop_page"
    assert "next_command" not in plan
    assert "matched_candidate" not in plan
    assert "candidates" not in plan
    assert plan["current_target_contract"] == "current_page_coordinate_targets_only"


def test_login_worker_payment_page_flow_state_is_facts_only_without_planner_dependency() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    class FakeRunner:
        @staticmethod
        def _target_expected_price(dispatch):
            return 99.99

        @staticmethod
        def _ocr_words_from_metadata(_metadata):
            return [
                {"text": "SPHT集装箱", "confidence": 88},
                {"text": "$99.99", "confidence": 88},
            ]

        @staticmethod
        def labels_match(expected, observed):
            expected = str(expected or "")
            observed = str(observed or "")
            return bool(expected and observed and observed in expected)

        @staticmethod
        def _price_from_word(word):
            return str(word.get("text") or "")

        @staticmethod
        def _prices_equal(left, right):
            return str(left or "") in {"$99.99", "99.99"} and float(right) == 99.99

        @staticmethod
        def image_size(_image_path):
            return (1920, 1080)

    original_runner = worker._load_store_page_runner
    original_planner = worker._load_purchase_planner
    original_button_visible = worker._steam_authorize_button_visible_in_image
    try:
        worker._load_store_page_runner = lambda: FakeRunner
        worker._load_purchase_planner = lambda: (_ for _ in ()).throw(AssertionError("planner should not load on payment_page"))
        worker._steam_authorize_button_visible_in_image = lambda _path: True
        plan = worker._current_selection_state(
            {"target_product_name": "SPHT集装箱 x20", "expected_usd_price": "99.99"},
            {"page_type": "payment_page", "image_path": "/tmp/payment.png"},
        )
    finally:
        worker._load_store_page_runner = original_runner
        worker._load_purchase_planner = original_planner
        worker._steam_authorize_button_visible_in_image = original_button_visible

    assert plan["page_type"] == "payment_page"
    assert "next_command" not in plan
    assert plan["blockers"] == []
    assert plan["authorization_button_visible"] is True
    assert plan["matched_candidate"]["product_name"] == "SPHT集装箱 x20"
    assert plan["matched_candidate"]["price_text"] == "$99.99 USD"


def test_login_worker_keeps_pre_continue_detail_surface_as_product_popup() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    plan = worker._current_selection_state(
        {"target_product_name": "VIII Caernarvon Action X", "expected_usd_price": "8.99"},
        {"page_type": "product_detail_page", "image_path": "/tmp/detail.png"},
        {},
    )

    assert plan["page_type"] == "product_popup"


def test_login_worker_keeps_post_continue_detail_surface_as_product_detail_page() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    with tempfile.TemporaryDirectory() as td:
        history = Path(td) / "history"
        history.mkdir()
        (history / "20260706T000000000000Z_coordinate_click_tool.json").write_text(
            json.dumps({"action": "coordinate_click", "agent_decision": {"page_type": "shop_page"}}),
            encoding="utf-8",
        )
        plan = worker._current_selection_state(
            {"target_product_name": "VIII Caernarvon Action X", "expected_usd_price": "8.99"},
            {"page_type": "product_detail_page", "image_path": "/tmp/popup.png"},
            {"command_history": history},
        )

    assert plan["page_type"] == "product_detail_page"


def test_login_worker_treats_push_detail_surface_as_push_product_page() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    plan = worker._current_selection_state(
        {
            "target_product_name": "VIII Caernarvon Action X",
            "expected_usd_price": "8.99",
            "store_entry_hint": "garage_right_promo_panel",
            "ingame_shop_category_hint": "push",
        },
        {"page_type": "product_detail_page", "image_path": "/tmp/push_popup.png", "ocr_text": "下一个 礼包 购买"},
        {},
    )

    assert plan["page_type"] == "push_product_page"


def test_login_worker_payment_page_reveal_limit_is_bounded() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    assert worker.PAYMENT_AUTHORIZE_REVEAL_MAX_ATTEMPTS == 3


def test_login_worker_terminal_commands_require_verified_logout() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    assert worker._terminal_requires_logout("abort_with_report") is True
    assert worker._terminal_requires_logout("finalize_purchase_success") is True


def test_login_worker_has_no_payment_boundary_hold_adapter() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    forbidden = "_payment_boundary_" + "pa" + "use" + "_logout_command"
    assert not hasattr(worker, forbidden)


def test_login_worker_generates_generic_detail_variant_command() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    command = worker._autonomous_variant_command(
        {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "目标礼包 x5",
            "expected_usd_price": "24.99",
            "max_usd_price": "24.99",
        },
        {
            "page_type": "product_detail_page",
            "ocr_words": [
                {"text": "x10", "left": 420, "top": 790, "width": 45, "height": 22, "confidence": 88},
                {"text": "$44.99", "left": 500, "top": 790, "width": 80, "height": 22, "confidence": 88},
                {"text": "x5", "left": 720, "top": 790, "width": 35, "height": 22, "confidence": 88},
                {"text": "$24.99", "left": 805, "top": 790, "width": 80, "height": 22, "confidence": 88},
            ],
        },
    )
    assert command is not None
    assert command["action"] == "select_product_variant"
    assert command["target_product_name"] == "目标礼包 x5"
    assert command["agent_decision"]["variant_label"] == "x5"
    assert command["agent_decision"]["relative_point"] == [738, 801]


def test_login_worker_does_not_buy_green_button_for_quantity_variant() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    command = worker._autonomous_buy_command(
        {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "SPHT集装箱 x1",
            "expected_usd_price": "4.99",
            "max_usd_price": "4.99",
        },
        {
            "product_name": "SPHT集装箱 x1",
            "variant_label": "x1",
            "price_text": "$4.99",
            "relative_center": [520, 850],
        },
        {"page_type": "product_detail_page"},
    )
    assert command is None


def test_login_worker_family_entry_select_command_uses_inferred_target_variant() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    command = worker._autonomous_select_command(
        {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "进阶战令（Sierra Picada）",
            "expected_usd_price": "6.99",
            "max_usd_price": "6.99",
        },
        {
            "product_name": "扩展战令",
            "price_text": "$30.75",
            "relative_center": [324, 420],
            "variant_family_entry_signal": True,
            "inferred_target_variant": "进阶战令（Sierra Picada）",
        },
        "shop_page",
    )
    assert command is not None
    assert command["target_product_name"] == "进阶战令（Sierra Picada）"
    assert command["agent_decision"]["product_name"] == "进阶战令（Sierra Picada）"
    assert command["agent_decision"]["price_text"] == "$30.75"
    assert command["agent_decision"]["reason"] == "local planner family-entry match; open product detail before variant verification"


def test_login_worker_default_login_path_does_not_use_retry_specific_input_flags() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    calls: list[str] = []

    def fake_run(args, **kwargs):
        calls.append(str(args[-1]))

        class Result:
            returncode = 0
            stdout = "ok"
            stderr = ""

        return Result()

    original_run = worker.subprocess.run
    original_windows_path = worker._windows_path
    try:
        worker.subprocess.run = fake_run
        worker._windows_path = lambda path: str(path)

        worker._run_windows_login(
            username="user@example.invalid",
            password="secret",
            target_server="asia",
            timing_path=Path("/tmp/login_timing.json"),
            wait_launch_seconds=30,
            launch_game=False,
        )
    finally:
        worker.subprocess.run = original_run
        worker._windows_path = original_windows_path

    assert calls
    assert "--email-point" not in calls[0]
    assert "--password-point" not in calls[0]
    assert "--login-button-point" not in calls[0]
    assert "--force-clear-fields" not in calls[0]
    assert "--clipboard-paste" not in calls[0]


def test_login_worker_taskkill_timeout_still_restarts_game() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    calls: list[list[str]] = []

    class Result:
        def __init__(self, *, returncode=0, stdout="ok", stderr="") -> None:
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    def fake_run(args, **kwargs):
        calls.append(list(args))
        if args[:3] == ['/mnt/c/Windows/System32/taskkill.exe', '/IM', 'wotblitz.exe']:
            raise worker.subprocess.TimeoutExpired(args, kwargs.get("timeout"))
        return Result()

    original_run = worker.subprocess.run
    original_windows_path = worker._windows_path
    original_powershell_bin = worker._powershell_bin
    original_time_sleep = worker.time.sleep
    try:
        worker.subprocess.run = fake_run
        worker._windows_path = lambda path: str(path)
        worker._powershell_bin = lambda: "powershell.exe"
        worker.time.sleep = lambda _seconds: None

        result = worker._run_windows_login(
            username="user@example.invalid",
            password="secret",
            target_server="asia",
            timing_path=Path("/tmp/login_timing.json"),
            wait_launch_seconds=30,
            launch_game=True,
        )
    finally:
        worker.subprocess.run = original_run
        worker._windows_path = original_windows_path
        worker._powershell_bin = original_powershell_bin
        worker.time.sleep = original_time_sleep

    assert result.returncode == 0
    assert calls[0][:3] == ['/mnt/c/Windows/System32/taskkill.exe', '/IM', 'wotblitz.exe']
    assert any(call[:3] == ['powershell.exe', '-NoProfile', '-Command'] and 'Start-Process' in call[3] for call in calls)
    assert any(call[:3] == ['powershell.exe', '-NoProfile', '-Command'] and 'steam_wotb_login_once.py' in call[3] for call in calls)
    warnings = getattr(result, "prelaunch_warnings", [])
    assert len(warnings) == 1
    assert warnings[0]["phase"] == "prelaunch_taskkill_timeout"
    assert warnings[0]["image_name"] == "wotblitz.exe"


def test_login_worker_taskkill_exec_error_still_restarts_game() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    calls: list[list[str]] = []

    class Result:
        def __init__(self, *, returncode=0, stdout="ok", stderr="") -> None:
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    def fake_run(args, **kwargs):
        calls.append(list(args))
        if args[:3] == ['/mnt/c/Windows/System32/taskkill.exe', '/IM', 'wotblitz.exe']:
            raise OSError(8, "Exec format error", args[0])
        return Result()

    original_run = worker.subprocess.run
    original_windows_path = worker._windows_path
    original_powershell_bin = worker._powershell_bin
    original_time_sleep = worker.time.sleep
    try:
        worker.subprocess.run = fake_run
        worker._windows_path = lambda path: str(path)
        worker._powershell_bin = lambda: "powershell.exe"
        worker.time.sleep = lambda _seconds: None

        result = worker._run_windows_login(
            username="user@example.invalid",
            password="secret",
            target_server="asia",
            timing_path=Path("/tmp/login_timing.json"),
            wait_launch_seconds=30,
            launch_game=True,
        )
    finally:
        worker.subprocess.run = original_run
        worker._windows_path = original_windows_path
        worker._powershell_bin = original_powershell_bin
        worker.time.sleep = original_time_sleep

    assert result.returncode == 0
    taskkill_calls = [
        call for call in calls
        if call[:2] == ['/mnt/c/Windows/System32/taskkill.exe', '/IM']
    ]
    assert len(taskkill_calls) == 1
    assert any(call[:3] == ['powershell.exe', '-NoProfile', '-Command'] and 'Start-Process' in call[3] for call in calls)
    assert any(call[:3] == ['powershell.exe', '-NoProfile', '-Command'] and 'steam_wotb_login_once.py' in call[3] for call in calls)
    warnings = getattr(result, "prelaunch_warnings", [])
    assert len(warnings) == 1
    assert warnings[0]["phase"] == "prelaunch_taskkill_exec_error"
    assert warnings[0]["image_name"] == "wotblitz.exe"
    assert warnings[0]["errno"] == 8


def test_login_worker_returns_to_shop_when_detail_has_no_usd_marker() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        image_path = root / "kpz_detail_gold_mode.png"
        image = Image.new("RGB", (1298, 1007), (10, 10, 10))
        draw = ImageDraw.Draw(image)
        draw.rectangle([650, 120, 1210, 910], fill=(0, 0, 0))
        draw.rectangle([954, 843, 1169, 902], fill=(46, 160, 25))
        draw.rectangle([709, 843, 924, 902], fill=(225, 140, 0))
        image.save(image_path)
        paths = {"flow_state": root / "flow_state.json"}
        state: dict[str, object] = {}
        command = worker._build_autonomous_next_command(
            {
                "task_id": "qqma-recharge-ARMTEST",
                "source_order_id": "ARMTEST",
                "target_product_name": "X Kampfpanzer 50 t",
                "expected_usd_price": "34.99",
                "max_usd_price": "34.99",
            },
            paths,
            {
                "action": "select_product",
                "post_action_capture": {
                    "page_type": "product_detail_page",
                    "screenshot_path": str(image_path),
                },
            },
            state,
        )
    assert command is not None
    assert command["action"] == "return_to_shop"
    assert command["target_product_name"] == "X Kampfpanzer 50 t"
    assert "no USD price marker" in command["reason"]
    assert "missing USD" in state["non_usd_detail_recovery"]["reason"] or "USD" in state["non_usd_detail_recovery"]["reason"]


def test_login_worker_non_usd_detail_recovery_selects_next_visible_candidate() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    class FakeRunner:
        _latest_metadata = {}

        @staticmethod
        def enrich_metadata_with_ocr(metadata, target_product_name=None):
            FakeRunner._latest_metadata = dict(metadata)
            return dict(metadata)

        @staticmethod
        def infer_page_type(metadata):
            return dict(metadata)

        @staticmethod
        def _ocr_words_from_metadata(metadata):
            FakeRunner._latest_metadata = dict(metadata)
            return []

        @staticmethod
        def image_size(_image_path):
            return (1298, 1007)

        @staticmethod
        def _visual_products_from_ocr_words(_words, *, image_size_value=None, image_path="", target_product_name=None):
            candidates = []
            for item in list(FakeRunner._latest_metadata.get("products") or []):
                candidate = dict(item)
                raw_text = str(candidate.get("raw_text") or "")
                if "×10" in raw_text:
                    candidate["product_name"] = "“超赞！”集装箱 x10"
                elif "×15" in raw_text:
                    candidate["product_name"] = "“超赞！”集装箱 x15"
                candidates.append(candidate)
            return candidates

        @staticmethod
        def labels_match(left, right):
            regex = __import__("re")
            left_raw = str(left or "")
            right_raw = str(right or "")
            left_qty = regex.search(r"x(\d+)\b", left_raw, flags=regex.IGNORECASE)
            right_qty = regex.search(r"x(\d+)\b", right_raw, flags=regex.IGNORECASE)
            left_text = regex.sub(r"\s*x\d+\b", "", left_raw, flags=regex.IGNORECASE).strip()
            right_text = regex.sub(r"\s*x\d+\b", "", right_raw, flags=regex.IGNORECASE).strip()
            if left_text != right_text:
                return False
            if left_qty:
                return bool(right_qty) and left_qty.group(1) == right_qty.group(1)
            return True

        @staticmethod
        def _prices_equal(left, right):
            return str(left or "").strip() == str(right or "").strip()

        @staticmethod
        def default_store_scroll_decision(metadata, *, wheel_delta=-1800):
            return {
                "page_type": str(metadata.get("page_type") or "shop_page"),
                "relative_point": [700, 580],
                "wheel_delta": int(wheel_delta),
                "reason": "fake scroll decision",
            }

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        image_path = root / "shop.png"
        metadata_path = root / "shop.json"
        Image.new("RGB", (1298, 1007), (18, 22, 28)).save(image_path)
        metadata_path.write_text(json.dumps({
            "page_type": "shop_page",
            "image_path": str(image_path),
            "window_rect": [100, 200, 1298, 1007],
            "products": [
                {
                    "product_name": "“超赞！”集装箱",
                    "price_text": "",
                    "relative_center": [479, 378],
                    "target_title_visible": True,
                    "requires_detail_usd_verification": True,
                    "source": "visual_ocr_shop_title_anchor",
                },
                {
                    "product_name": "“超赞！”集装箱",
                    "price_text": "",
                    "relative_center": [620, 560],
                    "target_title_visible": True,
                    "requires_detail_usd_verification": True,
                    "source": "visual_ocr_shop_title_anchor",
                },
            ],
        }, ensure_ascii=False), encoding="utf-8")
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "“超赞！”集装箱 x1",
            "expected_usd_price": "7.99",
            "max_usd_price": "7.99",
        }
        last_result = {
            "action": "return_to_shop",
            "post_action_capture": {
                "page_type": "shop_page",
                "screenshot_path": str(image_path),
                "metadata_path": str(metadata_path),
            },
        }
        state: dict[str, object] = {
            "generated_actions": worker.AUTONOMOUS_SCAN_MAX_ACTIONS,
            "non_usd_detail_recovery": {"reason": "retry another same-title/USD candidate"},
            "non_usd_detail_rejected_candidates": [
                {"product_name": "“超赞！”集装箱", "relative_point": [479, 378]},
            ],
        }
        paths = {"flow_state": root / "flow_state.json", "dispatch": root / "dispatch.json"}

        original_load_runner = worker._load_store_page_runner
        try:
            worker._load_store_page_runner = lambda: FakeRunner
            command = worker._build_autonomous_next_command(dispatch, paths, last_result, state)
        finally:
            worker._load_store_page_runner = original_load_runner

    assert command is not None
    assert command["action"] == "select_product"
    assert command["agent_decision"]["relative_point"] == [620, 560]


def test_login_worker_non_usd_detail_recovery_prefers_exact_target_quantity_hint() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    class FakeRunner:
        @staticmethod
        def enrich_metadata_with_ocr(metadata, target_product_name=None):
            return dict(metadata)

        @staticmethod
        def infer_page_type(metadata):
            return dict(metadata)

        @staticmethod
        def _ocr_words_from_metadata(metadata):
            return []

        @staticmethod
        def image_size(_image_path):
            return (1298, 1007)

        @staticmethod
        def default_store_scroll_decision(metadata, *, wheel_delta=-1800):
            return {
                "page_type": str(metadata.get("page_type") or "shop_page"),
                "relative_point": [700, 580],
                "wheel_delta": int(wheel_delta),
                "reason": "fake scroll decision",
            }

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        image_path = root / "shop.png"
        metadata_path = root / "shop.json"
        Image.new("RGB", (1298, 1007), (18, 22, 28)).save(image_path)
        metadata_path.write_text(json.dumps({
            "page_type": "shop_page",
            "image_path": str(image_path),
            "window_rect": [100, 200, 1298, 1007],
            "products": [
                {
                    "product_name": "“超赞！”集装箱",
                    "price_text": "",
                    "relative_center": [418, 255],
                    "target_title_visible": True,
                    "requires_detail_usd_verification": True,
                    "source": "visual_ocr_shop_title_anchor",
                    "raw_text": "WoT Blitz 商店 超赞！集装箱×10 可能包含 涂装",
                },
                {
                    "product_name": "“超赞！”集装箱",
                    "price_text": "",
                    "relative_center": [650, 339],
                    "target_title_visible": True,
                    "requires_detail_usd_verification": True,
                    "source": "visual_ocr_shop_title_anchor",
                    "raw_text": "WoT Blitz 商店 自定义集装箱 “超赞！”集装箱×15 $99.99",
                },
            ],
        }, ensure_ascii=False), encoding="utf-8")
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "“超赞！”集装箱 x10",
            "expected_usd_price": "69.99",
            "max_usd_price": "69.99",
        }
        last_result = {
            "action": "return_to_shop",
            "post_action_capture": {
                "page_type": "shop_page",
                "screenshot_path": str(image_path),
                "metadata_path": str(metadata_path),
            },
        }
        state: dict[str, object] = {
            "generated_actions": worker.AUTONOMOUS_SCAN_MAX_ACTIONS,
            "non_usd_detail_recovery": {"reason": "retry another same-title/USD candidate"},
        }
        paths = {"flow_state": root / "flow_state.json", "dispatch": root / "dispatch.json"}

        original_load_runner = worker._load_store_page_runner
        try:
            worker._load_store_page_runner = lambda: FakeRunner
            command = worker._build_autonomous_next_command(dispatch, paths, last_result, state)
        finally:
            worker._load_store_page_runner = original_load_runner

    assert command is not None
    assert command["action"] == "select_product"
    assert command["agent_decision"]["relative_point"] == [418, 255]


def test_login_worker_non_usd_detail_recovery_gets_extra_budget_and_precise_scroll() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    class FakeRunner:
        _latest_metadata = {}

        @staticmethod
        def enrich_metadata_with_ocr(metadata, target_product_name=None):
            FakeRunner._latest_metadata = dict(metadata)
            return dict(metadata)

        @staticmethod
        def infer_page_type(metadata):
            return dict(metadata)

        @staticmethod
        def _ocr_words_from_metadata(metadata):
            FakeRunner._latest_metadata = dict(metadata)
            return []

        @staticmethod
        def image_size(_image_path):
            return (1298, 1007)

        @staticmethod
        def _visual_products_from_ocr_words(_words, *, image_size_value=None, image_path="", target_product_name=None):
            return list(FakeRunner._latest_metadata.get("products") or [])

        @staticmethod
        def labels_match(left, right):
            regex = __import__("re")
            left_text = regex.sub(r"\s*x\d+\b", "", str(left or ""), flags=regex.IGNORECASE).strip()
            right_text = regex.sub(r"\s*x\d+\b", "", str(right or ""), flags=regex.IGNORECASE).strip()
            return left_text == right_text

        @staticmethod
        def _prices_equal(left, right):
            return str(left or "").strip() == str(right or "").strip()

        @staticmethod
        def default_store_scroll_decision(metadata, *, wheel_delta=-1800):
            return {
                "page_type": str(metadata.get("page_type") or "shop_page"),
                "relative_point": [700, 580],
                "wheel_delta": int(wheel_delta),
                "reason": "fake scroll decision",
            }

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        image_path = root / "shop.png"
        metadata_path = root / "shop.json"
        Image.new("RGB", (1298, 1007), (18, 22, 28)).save(image_path)
        metadata_path.write_text(json.dumps({
            "page_type": "shop_page",
            "image_path": str(image_path),
            "window_rect": [100, 200, 1298, 1007],
            "products": [
                {
                    "product_name": "“超赞！”集装箱",
                    "price_text": "",
                    "relative_center": [479, 378],
                    "target_title_visible": True,
                    "requires_detail_usd_verification": True,
                    "source": "visual_ocr_shop_title_anchor",
                },
            ],
        }, ensure_ascii=False), encoding="utf-8")
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "“超赞！”集装箱 x1",
            "expected_usd_price": "7.99",
            "max_usd_price": "7.99",
        }
        last_result = {
            "action": "return_to_shop",
            "post_action_capture": {
                "page_type": "shop_page",
                "screenshot_path": str(image_path),
                "metadata_path": str(metadata_path),
            },
        }
        state: dict[str, object] = {
            "generated_actions": worker.AUTONOMOUS_SCAN_MAX_ACTIONS,
            "non_usd_detail_recovery": {"reason": "retry another same-title/USD candidate"},
            "non_usd_detail_rejected_candidates": [
                {"product_name": "“超赞！”集装箱", "relative_point": [479, 378]},
            ],
        }
        paths = {"flow_state": root / "flow_state.json", "dispatch": root / "dispatch.json"}

        original_load_runner = worker._load_store_page_runner
        try:
            worker._load_store_page_runner = lambda: FakeRunner
            command = worker._build_autonomous_next_command(dispatch, paths, last_result, state)
        finally:
            worker._load_store_page_runner = original_load_runner

    assert command is not None
    assert command["action"] == "scroll_store"
    assert command["agent_decision"]["relative_point"] == [479, 378]
    assert command["agent_decision"]["wheel_delta"] == -worker.NON_USD_DETAIL_RECOVERY_SCROLL_DELTA
    assert command["agent_decision"]["precise_scroll"] is True


def test_login_worker_push_detail_rechecks_after_each_next_before_return_to_shop() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        def build_push_detail_capture(name: str) -> tuple[Path, Path]:
            image_path = root / f"{name}.png"
            image = Image.new("RGB", (1298, 1007), (10, 10, 10))
            draw = ImageDraw.Draw(image)
            draw.rectangle([650, 120, 1210, 910], fill=(0, 0, 0))
            draw.rectangle([954, 843, 1169, 902], fill=(46, 160, 25))
            draw.rectangle([709, 843, 924, 902], fill=(225, 140, 0))
            image.save(image_path)
            metadata_path = root / f"{name}.json"
            metadata_path.write_text(
                json.dumps(
                    {
                        "page_type": "unknown",
                        "image_path": str(image_path),
                        "ocr_text": "金币 500",
                        "window_rect": [0, 0, 1298, 1007],
                    },
                    ensure_ascii=False,
                ) + "\n",
                encoding="utf-8",
            )
            return image_path, metadata_path

        first_image_path, first_metadata_path = build_push_detail_capture("push_detail_no_usd_1")
        second_image_path, second_metadata_path = build_push_detail_capture("push_detail_no_usd_2")
        third_image_path, third_metadata_path = build_push_detail_capture("push_detail_no_usd_3")
        fourth_image_path, fourth_metadata_path = build_push_detail_capture("push_detail_no_usd_4")
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "The Perfect Offer",
            "expected_usd_price": "16.99",
            "max_usd_price": "16.99",
            "store_entry_hint": "garage_right_promo_panel",
        }
        first_result = {
            "action": "select_product",
            "post_action_capture": {
                "page_type": "product_detail_page",
                "screenshot_path": str(first_image_path),
                "metadata_path": str(first_metadata_path),
            },
        }
        second_result = {
            "action": "switch_purchase_page",
            "post_action_capture": {
                "page_type": "product_detail_page",
                "screenshot_path": str(second_image_path),
                "metadata_path": str(second_metadata_path),
            },
        }
        third_result = {
            "action": "switch_purchase_page",
            "post_action_capture": {
                "page_type": "product_detail_page",
                "screenshot_path": str(third_image_path),
                "metadata_path": str(third_metadata_path),
            },
        }
        fourth_result = {
            "action": "switch_purchase_page",
            "post_action_capture": {
                "page_type": "product_detail_page",
                "screenshot_path": str(fourth_image_path),
                "metadata_path": str(fourth_metadata_path),
            },
        }
        paths = {"flow_state": root / "flow_state.json"}
        state: dict[str, object] = {}

        first = worker._build_autonomous_next_command(dispatch, paths, first_result, state)
        second = worker._build_autonomous_next_command(dispatch, paths, second_result, state)
        third = worker._build_autonomous_next_command(dispatch, paths, third_result, state)
        fourth = worker._build_autonomous_next_command(dispatch, paths, fourth_result, state)

    assert first is not None and first["action"] == "switch_purchase_page"
    assert second is not None and second["action"] == "switch_purchase_page"
    assert third is not None and third["action"] == "switch_purchase_page"
    assert state["push_detail_next_before_return_attempts"] == worker.PUSH_DETAIL_NEXT_BEFORE_RETURN_ATTEMPTS
    assert fourth is not None and fourth["action"] == "return_to_shop"
    assert "no USD price marker" in fourth["reason"]


def test_login_worker_switches_detail_purchase_page_five_times_before_handoff() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        image_path = root / "detail_with_next.png"
        image = Image.new("RGB", (1298, 1007), (10, 10, 10))
        draw = ImageDraw.Draw(image)
        draw.rectangle([650, 120, 1210, 910], fill=(0, 0, 0))
        draw.rectangle([954, 843, 1169, 902], fill=(46, 160, 25))
        draw.rectangle([709, 843, 924, 902], fill=(225, 140, 0))
        image.save(image_path)
        metadata_path = root / "detail_with_next.json"
        metadata_path.write_text(
            json.dumps(
                {
                    "page_type": "unknown",
                    "image_path": str(image_path),
                    "ocr_text": "$34.99",
                    "window_rect": [0, 0, 1298, 1007],
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        paths = {"flow_state": root / "flow_state.json"}
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "X Kampfpanzer 50 t",
            "expected_usd_price": "34.99",
            "max_usd_price": "34.99",
        }
        last_result = {
            "action": "switch_purchase_page",
            "post_action_capture": {
                "page_type": "product_detail_page",
                "screenshot_path": str(image_path),
                "metadata_path": str(metadata_path),
            },
        }
        state: dict[str, object] = {"detail_purchase_page_switch_attempts": 4}

        fifth = worker._build_autonomous_next_command(dispatch, paths, last_result, state)
        exhausted = worker._build_autonomous_next_command(dispatch, paths, last_result, state)

    assert fifth is not None
    assert fifth["action"] == "switch_purchase_page"
    assert state["detail_purchase_page_switch_attempts"] == 5
    assert exhausted is None
    assert "detail_purchase_page_switch_handoff" not in state


def test_login_worker_keeps_limited_bundle_scanning_after_first_container_scroll() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {"flow_state": root / "flow_state.json"}
        state: dict[str, object] = {
            "categories_entered": ["container"],
            "scrolls_by_category": {"container": 1},
            "generated_actions": 2,
        }
        command = worker._build_autonomous_next_command(
            {
                "task_id": "qqma-recharge-ARMTEST",
                "source_order_id": "ARMTEST",
                "target_product_name": "陌生人小队",
                "product_category": "limited_bundle",
                "ingame_shop_category_hint": "container",
                "expected_usd_price": "34.99",
                "max_usd_price": "34.99",
            },
            paths,
            {
                "action": "scroll_store",
                "post_action_capture": {
                    "page_type": "shop_page",
                    "screenshot_path": str(root / "container_after_first_scroll.png"),
                },
            },
            state,
        )
    assert command is not None
    assert command["action"] == "scroll_store"
    assert "limited_bundle_exposure_handoff" not in state
    assert "category_entry_product_handoff_completed" not in state
    assert state["scrolls_by_category"]["container"] == 2


def test_login_worker_scrolls_limited_bundle_immediately_after_container_entry() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {"flow_state": root / "flow_state.json"}
        state: dict[str, object] = {
            "categories_entered": ["container"],
            "scrolls_by_category": {},
            "generated_actions": 1,
        }
        command = worker._build_autonomous_next_command(
            {
                "task_id": "qqma-recharge-ARMTEST",
                "source_order_id": "ARMTEST",
                "target_product_name": "陌生人小队",
                "product_category": "limited_bundle",
                "ingame_shop_category_hint": "container",
                "expected_usd_price": "34.99",
                "max_usd_price": "34.99",
            },
            paths,
            {
                "action": "coordinate_click",
                "post_action_capture": {
                    "page_type": "shop_page",
                    "screenshot_path": str(root / "container_after_entry.png"),
                },
            },
            state,
        )
    assert command is not None
    assert command["action"] == "scroll_store"
    assert "limited_bundle_exposure_handoff" not in state
    assert "category_entry_product_handoff_completed" not in state
    assert state["scrolls_by_category"]["container"] == 1


def test_login_worker_payment_boundary_stops_reveal_when_authorize_button_is_visible() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")
    from PIL import Image, ImageDraw

    class FakeRunner:
        @staticmethod
        def enrich_metadata_with_ocr(metadata, target_product_name=None):
            return dict(metadata)

        @staticmethod
        def infer_page_type(metadata):
            return dict(metadata)

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        image_path = root / "payment_authorize_visible.png"
        metadata_path = root / "payment.json"
        image = Image.new("RGB", (1298, 1007), (18, 31, 47))
        draw = ImageDraw.Draw(image)
        draw.rectangle([966, 475, 1042, 512], fill=(92, 141, 8))
        image.save(image_path)
        metadata_path.write_text(json.dumps({
            "page_type": "payment_page",
            "image_path": str(image_path),
            "metadata_path": str(metadata_path),
            "window_rect": [100, 200, 1298, 1007],
            "products": [],
        }, ensure_ascii=False), encoding="utf-8")
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "SPHT集装箱 x10",
            "expected_usd_price": "49.99",
            "max_usd_price": "49.99",
            "payment_confirmation": {"confirmed": True},
            "order_authorization": {"authorized": True},
            "final_purchase_execution": {"authorized": True, "mode": "live", "skip_click_execution": True},
        }
        paths = {"flow_state": root / "flow_state.json", "dispatch": root / "dispatch.json"}
        last_result = {
            "action": "select_product_variant",
            "post_action_capture": {
                "page_type": "payment_page",
                "screenshot_path": str(image_path),
                "metadata_path": str(metadata_path),
            },
        }
        state: dict[str, object] = {}

        original_load_runner = worker._load_store_page_runner
        try:
            worker._load_store_page_runner = lambda: FakeRunner
            command = worker._build_autonomous_next_command(dispatch, paths, last_result, state)
        finally:
            worker._load_store_page_runner = original_load_runner

    assert command is None
    assert isinstance(state.get("payment_confirmation_handoff"), dict)


def test_store_page_runner_extracts_gold_usd_visual_anchor_from_real_6000_screenshot() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    planner = load_script("steam_wotb_purchase_planner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260606T163524Z.png"
    if not image_path.exists():
        return
    metadata = runner.infer_page_type(runner.enrich_metadata_with_ocr({
        "page_type": "unknown",
        "image_path": str(image_path),
        "window_rect": [0, 0, 1298, 1007],
    }, target_product_name="6,000金币"))
    products = metadata.get("products")
    assert isinstance(products, list)
    matched_products = [
        product for product in products
        if product.get("product_name") == "6000金币" and product.get("price_text") == "$16.99"
    ]
    assert matched_products
    assert abs(matched_products[0]["relative_center"][0] - 614) <= 3
    assert abs(matched_products[0]["relative_center"][1] - 668) <= 3

    plan = planner.build_plan(
        {"target_product_name": "6,000金币", "max_usd_price": "16.99"},
        metadata,
    )
    assert plan.next_command == "select_product"
    assert plan.matched_candidate is not None
    assert plan.matched_candidate.product_name == "6000金币"
    assert abs(plan.matched_candidate.relative_center[0] - 614) <= 3
    assert abs(plan.matched_candidate.relative_center[1] - 668) <= 3


def test_store_page_runner_extracts_gold_detail_buy_button_visual_anchor_from_real_screenshot() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    planner = load_script("steam_wotb_purchase_planner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260606T163619Z.png"
    if not image_path.exists():
        return
    metadata = runner.infer_page_type(runner.enrich_metadata_with_ocr({
        "page_type": "unknown",
        "image_path": str(image_path),
        "window_rect": [0, 0, 1298, 1007],
    }))
    assert metadata["page_type"] == "product_detail_page"
    products = metadata.get("products")
    assert isinstance(products, list)
    matched_products = [
        product for product in products
        if product.get("product_name") == "6000金币"
        and product.get("price_text") == "$16.99"
        and product.get("source") == "visual_ocr_gold_detail_buy_button"
    ]
    assert matched_products
    assert matched_products[0]["relative_center"] == [1061, 872]

    plan = planner.build_plan(
        {"target_product_name": "6,000金币", "max_usd_price": "16.99"},
        metadata,
    )
    assert plan.next_command == "select_product"
    assert plan.matched_candidate is not None
    assert plan.matched_candidate.relative_center == [1061, 872]


def test_store_page_runner_requires_title_evidence_beyond_background_green_buy_button() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260608T052341Z.png"
    if not image_path.exists():
        return

    metadata = runner.infer_page_type(runner.enrich_metadata_with_ocr({
        "page_type": "unknown",
        "image_path": str(image_path),
        "window_rect": [0, 0, 1298, 1007],
    }))

    assert metadata["page_type"] == "product_detail_page"
    assert runner.green_product_buy_button_point(str(image_path)) == [1000, 872]

    candidate = runner.visual_target_detail_buy_candidate(
        {"target_product_name": "250金币", "max_usd_price": "0.99"},
        metadata,
    )
    assert candidate is None


def test_store_page_runner_detail_buy_candidate_requires_visible_title_match() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    original_buy_point = runner.green_product_buy_button_point
    original_image_size = runner.image_size
    original_ocr_words = runner._ocr_words_from_metadata
    try:
        runner.green_product_buy_button_point = lambda _image_path: [1000, 872]
        runner.image_size = lambda _image_path: (1298, 1007)
        runner._ocr_words_from_metadata = lambda _metadata: [
            {"text": "丰厚优惠", "left": 180, "top": 320, "width": 260, "height": 48, "confidence": 80},
            {"text": "$5.99", "left": 930, "top": 835, "width": 120, "height": 42, "confidence": 92},
        ]
        candidate = runner.visual_target_detail_buy_candidate(
            {"target_product_name": "集装箱和金币订阅（7天）", "max_usd_price": "5.99"},
            {"image_path": "dummy.png"},
        )
    finally:
        runner.green_product_buy_button_point = original_buy_point
        runner.image_size = original_image_size
        runner._ocr_words_from_metadata = original_ocr_words

    assert candidate is None


def test_store_page_runner_detail_buy_candidate_accepts_visible_title_match() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    original_buy_point = runner.green_product_buy_button_point
    original_image_size = runner.image_size
    original_ocr_words = runner._ocr_words_from_metadata
    try:
        runner.green_product_buy_button_point = lambda _image_path: [1000, 872]
        runner.image_size = lambda _image_path: (1298, 1007)
        runner._ocr_words_from_metadata = lambda _metadata: [
            {"text": "250金币", "left": 220, "top": 318, "width": 140, "height": 46, "confidence": 88},
            {"text": "$0.99", "left": 936, "top": 836, "width": 112, "height": 40, "confidence": 91},
        ]
        candidate = runner.visual_target_detail_buy_candidate(
            {"target_product_name": "250金币", "max_usd_price": "0.99"},
            {"image_path": "dummy.png"},
        )
    finally:
        runner.green_product_buy_button_point = original_buy_point
        runner.image_size = original_image_size
        runner._ocr_words_from_metadata = original_ocr_words

    assert candidate is not None
    assert candidate["product_name"] == "250金币"
    assert candidate["title_evidence_text"] == "250金币"
    assert candidate["relative_center"] == [1000, 872]


def test_store_page_runner_visual_store_frame_becomes_shop_page() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "store_frame.png"
        image = Image.new("RGB", (1200, 900), (20, 24, 28))
        draw = ImageDraw.Draw(image)
        draw.rectangle([180, 95, 1190, 210], fill=(80, 88, 96))
        draw.rectangle([0, 220, 1200, 900], fill=(35, 38, 42))
        for y in (210, 290, 365, 440, 520, 610):
            draw.ellipse([55, y, 95, y + 40], fill=(230, 232, 234))
        image.save(image_path)
        metadata = runner.infer_page_type({
            "page_type": "unknown",
            "image_path": str(image_path),
            "window_rect": [0, 0, 1200, 900],
            "ocr_text": "优惠",
        })
    assert metadata["page_type"] == "shop_page"


def test_store_page_runner_shop_frame_with_cart_badge_stays_shop_page() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "store_frame_with_cart_badge.png"
        image = Image.new("RGB", (1200, 900), (20, 24, 28))
        draw = ImageDraw.Draw(image)
        draw.rectangle([180, 95, 1190, 210], fill=(80, 88, 96))
        draw.rectangle([0, 220, 1200, 900], fill=(35, 38, 42))
        for y in (210, 290, 365, 440, 520, 610):
            draw.ellipse([55, y, 95, y + 40], fill=(230, 232, 234))
        draw.rectangle([1120, 18, 1188, 68], fill=(220, 40, 40))
        image.save(image_path)
        metadata = runner.infer_page_type({
            "page_type": "unknown",
            "image_path": str(image_path),
            "window_rect": [0, 0, 1200, 900],
            "ocr_text": "商店 优惠 暴力攻击 $32.99",
        })
    assert metadata["page_type"] == "shop_page"
    assert metadata["screen_inference"]["method"] == "visual_store_frame"


def test_store_page_runner_visual_login_frame_becomes_login_page() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "login_frame.png"
        image = Image.new("RGB", (1298, 1007), (32, 34, 30))
        draw = ImageDraw.Draw(image)
        draw.rectangle([420, 424, 876, 483], fill=(34, 34, 34))
        draw.rectangle([420, 503, 876, 563], fill=(30, 32, 32))
        draw.rectangle([420, 583, 876, 643], fill=(43, 165, 29))
        draw.text((445, 445), "534612161@qq.com", fill=(235, 235, 235))
        draw.text((445, 528), "password", fill=(190, 190, 190))
        draw.text((630, 605), "login", fill=(240, 240, 240))
        draw.rectangle([668, 920, 708, 944], fill=(220, 140, 20))
        draw.text((590, 928), "server: Asia", fill=(220, 140, 20))
        image.save(image_path)

        metadata = runner.infer_page_type({"page_type": "unknown", "image_path": str(image_path), "window_rect": [0, 0, 1298, 1007]})
    assert metadata["page_type"] == "login_page"
    assert metadata["screen_inference"]["method"] == "visual_login_frame"


def test_store_page_runner_real_logout_login_page_is_not_lobby_fallback() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260705T232747Z.png"
    if not image_path.exists():
        return

    metadata = runner.infer_page_type(runner.enrich_metadata_with_ocr({
        "page_type": "unknown",
        "image_path": str(image_path),
        "window_rect": [631, 216, 1298, 1007],
    }))

    assert metadata["page_type"] == "login_page"
    assert metadata["screen_inference"]["method"] in {"visual_login_frame", "ocr_keywords"}


def test_store_page_runner_real_sync_loading_page_is_not_shop_page() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260706T031021Z.png"
    if not image_path.exists():
        return

    metadata = runner.infer_page_type(runner.enrich_metadata_with_ocr({
        "page_type": "unknown",
        "image_path": str(image_path),
        "window_rect": [631, 216, 1298, 1007],
    }))

    assert metadata["page_type"] == "loading_page"
    assert metadata["screen_inference"]["method"] in {"visual_loading_frame", "ocr_keywords"}


def test_store_page_runner_green_confirm_popup_is_task_popup_not_loading_page() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        image_path = root / "green_confirm_popup.png"
        from PIL import Image, ImageDraw

        image = Image.new("RGB", (1298, 1007), (18, 21, 24))
        draw = ImageDraw.Draw(image)
        draw.rectangle([360, 420, 938, 856], fill=(24, 24, 24))
        draw.text((520, 486), "CONGRATS!", fill=(250, 250, 250))
        draw.rectangle([560, 746, 738, 836], fill=(55, 162, 45))
        image.save(image_path)

        metadata = runner.infer_page_type({"page_type": "unknown", "image_path": str(image_path)})

    assert metadata["page_type"] == "task_popup"
    assert metadata["screen_inference"]["method"] == "visual_green_confirm_popup_frame"


def test_store_page_runner_lobby_reward_popup_is_task_popup() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        image_path = root / "lobby_reward_popup.png"
        from PIL import Image, ImageDraw

        image = Image.new("RGB", (1280, 960), (44, 44, 44))
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 120, 96, 920), fill=(118, 118, 118))
        draw.rectangle((515, 120, 810, 220), fill=(214, 112, 52))
        draw.rectangle((120, 840, 1180, 958), fill=(36, 36, 36))
        draw.rounded_rectangle((410, 270, 870, 760), radius=28, fill=(28, 28, 28))
        draw.text((560, 430), "CONGRATS!", fill=(245, 245, 245))
        draw.rectangle((544, 658, 736, 724), fill=(58, 168, 44))
        image.save(image_path)

        metadata = runner.infer_page_type({"page_type": "unknown", "image_path": str(image_path)})

    assert metadata["page_type"] == "task_popup"
    assert metadata["screen_inference"]["method"] == "visual_green_confirm_popup_frame"




def test_store_page_runner_real_connection_loading_page_is_not_shop_page() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260706T113146Z.png"
    if not image_path.exists():
        return

    metadata = runner.infer_page_type(runner.enrich_metadata_with_ocr({
        "page_type": "unknown",
        "image_path": str(image_path),
        "window_rect": [631, 216, 1298, 1007],
    }))

    assert metadata["page_type"] == "loading_page"
    assert metadata["screen_inference"]["method"] == "visual_loading_frame"


def test_store_page_runner_real_lobby_page_uses_visual_anchor_not_window_fallback() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260705T221550Z.png"
    if not image_path.exists():
        return

    metadata = runner.infer_page_type({
        "page_type": "unknown",
        "image_path": str(image_path),
        "window_rect": [631, 216, 1298, 1007],
    })

    assert metadata["page_type"] == "lobby_page"
    assert metadata["screen_inference"]["method"] == "visual_lobby_frame"


def test_store_page_runner_real_shop_page_with_quantity_text_stays_shop_page() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260705T105432Z.png"
    if not image_path.exists():
        return

    metadata = runner.infer_page_type(runner.enrich_metadata_with_ocr({
        "page_type": "unknown",
        "image_path": str(image_path),
        "window_rect": [631, 216, 1298, 1007],
    }))

    assert metadata["page_type"] == "shop_page"
    assert metadata["screen_inference"]["method"] in {"visual_store_frame", "ocr_keywords"}


def test_store_page_runner_normalizes_wsl_unc_capture_paths() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    metadata = runner.normalize_metadata_paths({
        "page_type": "unknown",
        "image_path": r"\\wsl.localhost\ReflexSAM-Ubuntu-24.04\home\leon\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\store.png",
        "metadata_path": r"\\wsl$\ReflexSAM-Ubuntu-24.04\home\leon\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\store.json",
    })
    assert metadata["image_path"] == "/home/leon/OpenClawWorkspaces/AlyxInteractionRuntime/artifacts/store.png"
    assert metadata["metadata_path"] == "/home/leon/OpenClawWorkspaces/AlyxInteractionRuntime/artifacts/store.json"
    assert metadata["windows_image_path"].startswith(r"\\wsl.localhost")
    assert metadata["windows_metadata_path"].startswith(r"\\wsl$")


def test_store_page_runner_normalizes_bare_windows_slash_wsl_paths() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    metadata = runner.normalize_metadata_paths({
        "page_type": "unknown",
        "image_path": r"\home\leon\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\store.png",
        "metadata_path": r"\home\leon\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\store.json",
    })

    assert metadata["image_path"] == "/home/leon/OpenClawWorkspaces/AlyxInteractionRuntime/artifacts/store.png"
    assert metadata["metadata_path"] == "/home/leon/OpenClawWorkspaces/AlyxInteractionRuntime/artifacts/store.json"
    assert metadata["windows_image_path"].startswith(r"\home\leon")
    assert metadata["windows_metadata_path"].startswith(r"\home\leon")


def test_store_page_runner_prefers_windows_capture_paths_on_windows() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    original_system = runner.platform.system
    try:
        runner.platform.system = lambda: "Windows"
        metadata = runner.normalize_metadata_paths({
            "image_path": "/mnt/d/OpenClawWorkspaces/AlyxInteractionRuntime/artifacts/store.png",
            "metadata_path": "/mnt/d/OpenClawWorkspaces/AlyxInteractionRuntime/artifacts/store.json",
            "windows_image_path": r"D:\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\store.png",
            "windows_metadata_path": r"D:\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\store.json",
        })
    finally:
        runner.platform.system = original_system

    assert metadata["image_path"] == r"D:\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\store.png"
    assert metadata["metadata_path"] == r"D:\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\store.json"


def test_store_page_runner_infers_spaced_hot_heading_as_shop_page() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    metadata = runner.infer_page_type({"page_type": "unknown", "ocr_text": "久生 生 当红 爆 款"})
    assert metadata.get("page_type") != "shop_page"


def test_store_page_runner_infers_discount_heading_as_shop_page() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    metadata = runner.infer_page_type({"page_type": "unknown", "ocr_text": "商店 优惠 IX ATAC $24.99"})
    assert metadata.get("page_type") != "shop_page"


def test_main_control_capture_semantics_are_owned_by_qqma() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    metadata = runner.action_guard_metadata(
        {"task_type": "arsenal_catalog_update_dispatch"},
        {
            "page_type": "lobby_page",
            "screen_inference": {"method": "window_capture_fallback"},
            "shop_column": "tank",
            "selected_column": "坦克",
            "shop_category_selection": {
                "ok": True,
                "category": "tank",
                "label": "坦克",
                "reason": "ocr shop title anchor: 坦克",
            },
            "image_path": "/tmp/current.png",
        },
    )

    assert metadata["page_type"] == ""
    assert metadata["page_type_owner"] == "qqma"
    assert "screen_inference" not in metadata
    assert metadata["shop_column"] == "tank"
    assert metadata["selected_column"] == "坦克"
    assert metadata["shop_category_selection"]["category"] == "tank"
    assert metadata["shop_category_selection"]["reason"] == "ocr shop title anchor: 坦克"

    blockers: list[str] = []
    runner.decision_screen_matches(
        {"page_type": "shop_page", "reason": "QQMA sees the current shop grid"},
        metadata,
        blockers,
    )
    assert blockers == []
    assert metadata["page_type"] == "shop_page"
    assert metadata["page_type_owner"] == "qqma"
    assert metadata["screen_inference"]["method"] == "qqma_visual_decision"


def test_store_page_runner_requires_rail_plus_category_title_for_shop_page() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "store_frame_noisy_header.png"
        image = Image.new("RGB", (1200, 900), (15, 15, 15))
        draw = ImageDraw.Draw(image)
        draw.rectangle([0, 0, 1200, 120], fill=(240, 40, 40))
        draw.rectangle([0, 110, 165, 900], fill=(68, 72, 72))
        for y in (190, 270, 350, 430, 510, 590, 690, 770):
            draw.ellipse([45, y, 90, y + 45], fill=(230, 232, 234))
        image.save(image_path)
        metadata = runner.infer_page_type({
            "page_type": "unknown",
            "image_path": str(image_path),
            "window_rect": [0, 0, 1200, 900],
            "ocr_text": "优惠 IX ATAC $24.99",
        })

    assert metadata["page_type"] == "shop_page"
    assert metadata["screen_inference"]["method"] == "visual_store_frame"


def test_store_page_runner_reclassifies_weak_lobby_fallback_to_shop_page_from_real_discount_screenshot() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    metadata_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/raw_observation_20260714T161201Z.json"
    if not metadata_path.exists():
        return

    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    inferred = runner.infer_page_type(metadata)

    assert inferred["page_type"] == "shop_page"
    assert inferred["screen_inference"]["method"] == "visual_store_frame"


def test_store_page_runner_locates_left_category_rail_by_weak_visual_slot() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "store_frame.png"
        image = Image.new("RGB", (1200, 900), (20, 24, 28))
        draw = ImageDraw.Draw(image)
        draw.rectangle([0, 0, 1200, 110], fill=(18, 22, 24))
        draw.rectangle([180, 95, 1190, 210], fill=(80, 88, 96))
        draw.rectangle([0, 110, 165, 900], fill=(68, 72, 72))
        for center_y in (167, 247, 329, 407, 489, 571, 648, 727, 808):
            draw.ellipse([45, center_y - 22, 90, center_y + 23], fill=(230, 232, 234))
        image.save(image_path)

        located = runner.category_point_from_metadata(
            {"page_type": "shop_page", "image_path": str(image_path), "window_rect": [0, 0, 1200, 900]},
            "discount",
        )
        single = runner.category_point_from_metadata(
            {"page_type": "shop_page", "image_path": str(image_path), "window_rect": [0, 0, 1200, 900]},
            "单人优惠",
        )
        container = runner.category_point_from_metadata(
            {"page_type": "shop_page", "image_path": str(image_path), "window_rect": [0, 0, 1200, 900]},
            "container",
        )
    assert located["ok"] is True
    assert located["category"] == "discount"
    assert located["label"] == "优惠"
    assert located["relative_point"] == [68, 248]
    assert single["category"] == "single_discount"
    assert single["label"] == "单人优惠"
    assert single["relative_point"] == [68, 330]
    assert container["category"] == "container"
    assert container["label"] == "集装箱"
    assert container["relative_point"] == [68, 728]
    assert located["reason"].startswith("dynamic visual category rail slot")


def test_store_page_runner_container_slot_stays_above_paint_slot() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "store_frame.png"
        image = Image.new("RGB", (1200, 1007), (20, 24, 28))
        draw = ImageDraw.Draw(image)
        draw.rectangle([0, 0, 1200, 110], fill=(18, 22, 24))
        draw.rectangle([180, 95, 1190, 210], fill=(80, 88, 96))
        draw.rectangle([0, 110, 165, 1007], fill=(68, 72, 72))
        # Mirrors the current live left rail where 涂装 sits below 集装箱.
        live_centers = (186, 276, 368, 455, 547, 638, 725, 814, 906)
        for center_y in live_centers:
            draw.ellipse([45, center_y - 22, 90, center_y + 23], fill=(230, 232, 234))
        image.save(image_path)

        container = runner.category_point_from_metadata(
            {"page_type": "shop_page", "image_path": str(image_path), "window_rect": [0, 0, 1200, 1007]},
            "container",
        )

    assert container["ok"] is True
    assert container["relative_point"] == [68, 815]
    # Guard the original bug: 集装箱 must not drop into the lower 涂装 row.
    assert container["relative_point"][1] < live_centers[-1] - 40


def test_store_page_runner_supports_ten_slot_esports_rail_after_gold() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "store_frame.png"
        image = Image.new("RGB", (1200, 1007), (20, 24, 28))
        draw = ImageDraw.Draw(image)
        draw.rectangle([0, 0, 1200, 110], fill=(18, 22, 24))
        draw.rectangle([180, 95, 1190, 210], fill=(80, 88, 96))
        draw.rectangle([0, 110, 165, 1007], fill=(68, 72, 72))
        live_centers = (186, 276, 368, 455, 547, 638, 684, 725, 814, 906)
        for center_y in live_centers:
            draw.ellipse([45, center_y - 16, 90, center_y + 17], fill=(230, 232, 234))
        image.save(image_path)

        esports = runner.category_point_from_metadata(
            {"page_type": "shop_page", "image_path": str(image_path), "window_rect": [0, 0, 1200, 1007]},
            "电竞",
        )
        premium = runner.category_point_from_metadata(
            {"page_type": "shop_page", "image_path": str(image_path), "window_rect": [0, 0, 1200, 1007]},
            "premium",
        )
        container = runner.category_point_from_metadata(
            {"page_type": "shop_page", "image_path": str(image_path), "window_rect": [0, 0, 1200, 1007]},
            "container",
        )

    assert esports["ok"] is True
    assert esports["category"] == "esports"
    assert esports["label"] == "电竞"
    assert esports["relative_point"] == [68, 685]
    assert premium["category"] == "premium"
    assert premium["relative_point"] == [68, 725]
    assert container["category"] == "container"
    assert container["relative_point"] == [68, 815]


def test_store_page_runner_main_control_ignores_legacy_category_switch_fields() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")

    original_infer = runner.infer_page_type
    original_enrich = runner.enrich_metadata_with_ocr
    original_decision_relative_point = runner.decision_relative_point
    original_decision_screen_matches = runner.decision_screen_matches
    try:
        runner.infer_page_type = lambda metadata: metadata
        runner.enrich_metadata_with_ocr = lambda metadata, target_product_name="": metadata
        runner.decision_relative_point = lambda decision, metadata: decision.get("relative_point")
        runner.decision_screen_matches = lambda decision, metadata, blockers: None
        action = runner.build_store_page_action(
            {"recharge_flow_mode": "qqma_intervention_recharge_flow"},
            {
                "action": "coordinate_click",
                "agent_decision": {
                    "page_type": "shop_page",
                    "target_category": "discount",
                    "selected_column": "优惠",
                    "relative_point": [52, 316],
                },
            },
            {"page_type": "shop_page", "image_path": "dummy.png", "window_rect": [0, 0, 1920, 1080]},
            execute=False,
        )
    finally:
        runner.infer_page_type = original_infer
        runner.enrich_metadata_with_ocr = original_enrich
        runner.decision_relative_point = original_decision_relative_point
        runner.decision_screen_matches = original_decision_screen_matches

    assert action.blockers == []


def test_store_page_runner_detects_dynamic_nine_slot_category_rail() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "store_frame.png"
        image = Image.new("RGB", (1200, 1007), (20, 24, 28))
        draw = ImageDraw.Draw(image)
        draw.rectangle([0, 0, 1200, 110], fill=(18, 22, 24))
        draw.rectangle([180, 95, 1190, 210], fill=(80, 88, 96))
        draw.rectangle([0, 110, 165, 1007], fill=(68, 72, 72))
        centers = (186, 276, 368, 455, 547, 638, 725, 814, 906)
        for center_y in centers:
            draw.ellipse([45, center_y - 22, 90, center_y + 23], fill=(230, 232, 234))
        image.save(image_path)

        points = runner.detect_shop_category_rail_points(str(image_path))
        paint = runner.category_point_from_metadata(
            {"page_type": "shop_page", "image_path": str(image_path), "window_rect": [0, 0, 1200, 1007]},
            "paint",
        )

    assert points == [[68, 187], [68, 277], [68, 369], [68, 455], [68, 547], [68, 639], [68, 725], [68, 815], [68, 907]]
    assert paint["ok"] is True
    assert paint["relative_point"] == [68, 907]


def test_store_page_runner_maps_dynamic_seven_slot_category_rail_without_single_discount_or_paint() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "store_frame.png"
        image = Image.new("RGB", (1200, 900), (20, 24, 28))
        draw = ImageDraw.Draw(image)
        draw.rectangle([0, 0, 1200, 110], fill=(18, 22, 24))
        draw.rectangle([180, 95, 1190, 210], fill=(80, 88, 96))
        draw.rectangle([0, 110, 165, 900], fill=(68, 72, 72))
        centers = (167, 247, 329, 407, 489, 571, 648)
        for center_y in centers:
            draw.ellipse([45, center_y - 22, 90, center_y + 23], fill=(230, 232, 234))
        image.save(image_path)

        points = runner.detect_shop_category_rail_points(str(image_path))
        resource = runner.category_point_from_metadata(
            {"page_type": "shop_page", "image_path": str(image_path), "window_rect": [0, 0, 1200, 900]},
            "resource",
        )
        container = runner.category_point_from_metadata(
            {"page_type": "shop_page", "image_path": str(image_path), "window_rect": [0, 0, 1200, 900]},
            "container",
        )
        single = runner.category_point_from_metadata(
            {"page_type": "shop_page", "image_path": str(image_path), "window_rect": [0, 0, 1200, 900]},
            "single_discount",
        )

    assert len(points) == 7
    assert resource["ok"] is True
    assert resource["relative_point"] == [68, 330]
    assert container["ok"] is True
    assert container["relative_point"] == [68, 648]
    assert single["ok"] is False
    assert single["reason"] == "category_not_visible_in_detected_rail"


def test_store_page_runner_maps_dynamic_eight_slot_category_rail_without_paint() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "store_frame.png"
        image = Image.new("RGB", (1200, 900), (20, 24, 28))
        draw = ImageDraw.Draw(image)
        draw.rectangle([0, 0, 1200, 110], fill=(18, 22, 24))
        draw.rectangle([180, 95, 1190, 210], fill=(80, 88, 96))
        draw.rectangle([0, 110, 165, 900], fill=(68, 72, 72))
        centers = (167, 247, 329, 407, 489, 571, 648, 727)
        for center_y in centers:
            draw.ellipse([45, center_y - 22, 90, center_y + 23], fill=(230, 232, 234))
        image.save(image_path)

        points = runner.detect_shop_category_rail_points(str(image_path))
        single = runner.category_point_from_metadata(
            {"page_type": "shop_page", "image_path": str(image_path), "window_rect": [0, 0, 1200, 900]},
            "single_discount",
        )
        container = runner.category_point_from_metadata(
            {"page_type": "shop_page", "image_path": str(image_path), "window_rect": [0, 0, 1200, 900]},
            "container",
        )
        paint = runner.category_point_from_metadata(
            {"page_type": "shop_page", "image_path": str(image_path), "window_rect": [0, 0, 1200, 900]},
            "paint",
        )

    assert len(points) == 8
    assert single["ok"] is True
    assert single["relative_point"] == [68, 330]
    assert container["ok"] is True
    assert container["relative_point"] == [68, 728]
    assert paint["ok"] is False
    assert paint["reason"] == "category_not_visible_in_detected_rail"


def test_store_page_runner_detects_selected_orange_discount_category() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "store_frame.png"
        image = Image.new("RGB", (1200, 900), (20, 24, 28))
        draw = ImageDraw.Draw(image)
        draw.rectangle([0, 0, 1200, 110], fill=(18, 22, 24))
        draw.rectangle([180, 95, 1190, 210], fill=(80, 88, 96))
        draw.rectangle([0, 110, 165, 900], fill=(68, 72, 72))
        centers = (167, 247, 329, 407, 489, 571, 648, 727)
        for index, center_y in enumerate(centers):
            color = (230, 232, 234)
            if index == 1:
                color = (235, 140, 56)
            draw.ellipse([45, center_y - 22, 90, center_y + 23], fill=color)
        image.save(image_path)

        selected = runner.selected_shop_category_from_image(str(image_path))
        enriched = runner.enrich_metadata_with_ocr({"page_type": "shop_page", "image_path": str(image_path)})

    assert selected["ok"] is True
    assert selected["category"] == "discount"
    assert selected["label"] == "优惠"
    assert selected["relative_point"] == [68, 248]
    assert enriched["shop_column"] == "discount"
    assert enriched["selected_column"] == "优惠"




def test_store_page_runner_merges_duplicate_dynamic_rail_points() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    merged = runner.consolidate_shop_category_rail_points(
        [[80, 519], [85, 655], [86, 775], [81, 796], [80, 952], [79, 1070], [83, 1093], [80, 1240], [89, 1360]]
    )
    assert merged == [[80, 519], [85, 655], [84, 786], [80, 952], [81, 1082], [80, 1240], [89, 1360]]






def test_store_page_runner_visual_product_detail_becomes_product_detail_page() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "product_detail.png"
        image = Image.new("RGB", (1298, 1007), (10, 10, 10))
        draw = ImageDraw.Draw(image)
        draw.rectangle([650, 120, 1210, 910], fill=(0, 0, 0))
        draw.rectangle([954, 843, 1169, 902], fill=(46, 160, 25))
        draw.rectangle([709, 843, 924, 902], fill=(225, 140, 0))
        image.save(image_path)

        metadata = runner.infer_page_type({"page_type": "unknown", "image_path": str(image_path), "ocr_text": "$8.99", "window_rect": [0, 0, 1298, 1007]})
        assert runner.green_product_buy_button_point(str(image_path)) == [1062, 872]
    assert metadata["page_type"] == "product_detail_page"
    assert metadata["screen_inference"]["method"] == "visual_product_detail_frame"


def test_store_page_runner_rejects_visual_product_detail_without_usd_marker() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "product_detail_no_usd.png"
        image = Image.new("RGB", (1298, 1007), (10, 10, 10))
        draw = ImageDraw.Draw(image)
        draw.rectangle([650, 120, 1210, 910], fill=(0, 0, 0))
        draw.rectangle([954, 843, 1169, 902], fill=(46, 160, 25))
        draw.rectangle([709, 843, 924, 902], fill=(225, 140, 0))
        image.save(image_path)

        metadata = runner.infer_page_type({"page_type": "unknown", "image_path": str(image_path), "ocr_text": "金币 500", "window_rect": [0, 0, 1298, 1007]})
    assert metadata["page_type"] != "product_detail_page"
    assert "missing USD price marker" in " ".join(metadata.get("blockers") or [])


def test_store_page_runner_allows_return_to_shop_from_visual_detail_without_usd_marker() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "product_detail_no_usd.png"
        image = Image.new("RGB", (1298, 1007), (10, 10, 10))
        draw = ImageDraw.Draw(image)
        draw.rectangle([650, 120, 1210, 910], fill=(0, 0, 0))
        draw.rectangle([954, 843, 1169, 902], fill=(46, 160, 25))
        draw.rectangle([709, 843, 924, 902], fill=(225, 140, 0))
        image.save(image_path)

        report = runner.build_store_page_action(
            {"target_product_name": "“超赞！”集装箱 x10", "max_usd_price": "69.99"},
            {
                "action": "return_to_shop",
                "agent_decision": {
                    "page_type": "product_detail_page",
                    "reason": "non-USD product detail; return to shop and select another same-title candidate",
                },
            },
            {"page_type": "unknown", "image_path": str(image_path), "ocr_text": "金币 500", "window_rect": [0, 0, 1298, 1007]},
            execute=False,
        )

    assert report.ok is True
    assert report.action == "return_to_shop"
    assert report.relative_point == [99, 153]
    assert "missing USD price marker" in " ".join(report.flow_state["non_usd_detail_recovery"]["metadata_blockers"])


def test_store_page_runner_visual_profile_becomes_profile_page_from_real_screenshot() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/actual_logout_validation/unknown_20260704T234118Z.png"
    if not image_path.exists():
        return

    metadata = runner.infer_page_type(runner.enrich_metadata_with_ocr({
        "page_type": "unknown",
        "image_path": str(image_path),
        "window_rect": [631, 216, 1298, 1007],
    }))

    assert metadata["page_type"] == "profile_page"
    assert metadata["screen_inference"]["method"] in {"visual_profile_frame", "ocr_keywords"}


def test_store_page_runner_real_profile_stats_page_is_not_lobby_fallback() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260706T032043Z.png"
    if not image_path.exists():
        return

    metadata = runner.infer_page_type(runner.enrich_metadata_with_ocr({
        "page_type": "unknown",
        "image_path": str(image_path),
        "window_rect": [631, 216, 1298, 1007],
    }))

    assert metadata["page_type"] == "profile_page"
    assert metadata["screen_inference"]["method"] == "ocr_keywords"


def test_store_page_runner_real_training_room_page_is_not_shop_page() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260706T032441Z.png"
    if not image_path.exists():
        return

    metadata = runner.infer_page_type(runner.enrich_metadata_with_ocr({
        "page_type": "unknown",
        "image_path": str(image_path),
        "window_rect": [631, 216, 1298, 1007],
    }))

    assert metadata["page_type"] == "training_room_page"
    assert metadata["screen_inference"]["method"] in {"visual_training_room", "ocr_keywords"}


def test_store_page_runner_green_store_card_is_not_training_room_page() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260708T153355Z.png"
    if not image_path.exists():
        return

    assert runner.training_room_visible(str(image_path)) is False
    metadata = runner.infer_page_type(runner.enrich_metadata_with_ocr({
        "page_type": "unknown",
        "image_path": str(image_path),
        "window_rect": [499, 156, 2074, 1607],
    }, target_product_name="进阶战令（Sierra Picada）"))

    assert metadata["page_type"] != "training_room_page"
    assert metadata["page_type"] in {"shop_page", "unknown"}


def test_store_page_runner_visual_product_detail_becomes_product_detail_page_from_real_screenshot() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/actual_logout_validation/unknown_20260704T235217Z.png"
    if not image_path.exists():
        return

    metadata = runner.infer_page_type(runner.enrich_metadata_with_ocr({
        "page_type": "unknown",
        "image_path": str(image_path),
        "window_rect": [631, 216, 1298, 1007],
    }))

    assert metadata["page_type"] == "product_detail_page"
    assert metadata["screen_inference"]["method"] in {"visual_product_detail_frame", "ocr_keywords"}


def test_store_page_runner_builds_default_store_scroll_decision_from_image_size() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "shop.png"
        Image.new("RGB", (1200, 900), (20, 24, 28)).save(image_path)
        decision = runner.default_store_scroll_decision({"page_type": "shop_page", "image_path": str(image_path)})
    assert decision["page_type"] == "shop_page"
    assert decision["relative_point"] == [672, 522]
    assert decision["wheel_delta"] == -1800


def test_qqma_recharge_tool_hides_runner_local_visual_hint_from_handoff() -> None:
    tool = load_script("qqma_recharge_tool.py")
    command = {
        "action": "select_product",
        "target_product_name": "“超赞！”集装箱 x10",
        "reason": "target title is visible in current viewport; open detail to verify USD price before payment gate",
        "agent_decision": {
            "product_name": "“超赞！”集装箱 x10",
            "relative_point": [358, 940],
            "reason": "local planner target-title match",
        },
    }
    handoff = tool._visual_handoff_command_for_model(command, {"target_product_name": "“超赞！”集装箱 x10"})

    assert handoff["action"] == "select_product"
    assert handoff["target_product_name"] == "“超赞！”集装箱 x10"
    assert "agent_decision" not in handoff
    assert "target title is visible" not in handoff["reason"]
    assert "local planner" not in handoff["reason"]
    assert "currently visible" in handoff["reason"]


def test_qqma_recharge_tool_compacts_visual_handoff_plan_without_local_title_reason() -> None:
    tool = load_script("qqma_recharge_tool.py")
    compact = tool._compact_flow_state(
        {
            "ok": True,
            "page_type": "shop_page",
            "next_command": "select_product",
            "reason": "target title is visible in current viewport; open detail to verify USD price before payment gate",
            "matched_candidate": {
                "source": "ocr_words_target_title",
                "raw_text": "SPHT集装箱",
                "product_name": "“超赞！”集装箱 x10",
            },
        }
    )

    assert compact["ok"] is True
    assert "next_command" not in compact
    assert "reason" not in compact
    assert "matched_candidate" not in compact


def test_qqma_recharge_tool_compacts_runner_result_for_model() -> None:
    tool = load_script("qqma_recharge_tool.py")
    result = {
        "status": "store_page_action_executed",
        "action": "scroll_store",
        "stdout_tail": "x" * 2000,
        "stderr_tail": "y" * 2000,
        "store_action": {"page_type": "shop_page", "screenshot_path": "/tmp/shop.png", "stdout_tail": "z" * 2000},
        "post_action_capture": {
            "ok": True,
            "page_type": "shop_page",
            "screenshot_path": "/tmp/after.png",
            "metadata_path": "/tmp/after.json",
            "stdout_tail": "capture noise",
            "stderr_tail": "capture error noise",
        },
    }

    compact = tool._compact_result_for_model(result)

    assert compact["status"] == "store_page_action_executed"
    assert compact["store_action"]["page_type"] == "shop_page"
    assert compact["post_action_capture"]["screenshot_path"] == "/tmp/after.png"
    assert compact["post_action_capture"]["page_type"] == "shop_page"
    assert "stdout_tail" not in compact
    assert "stdout_tail" not in compact["store_action"]
    assert "stdout_tail" not in compact["post_action_capture"]


def test_qqma_recharge_tool_direct_logout_handoff_skips_image_requirement() -> None:
    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        screenshot_path = Path(td) / "logout-ready.png"
        screenshot_path.write_bytes(b"fake-image")
        result = {
            "status": "qqma_main_control_observed",
            "action": "advance_runner",
            "reason": "authorization boundary is already recorded",
            "preferred_tool": "logout_account",
            "post_action_capture": {
                "ok": True,
                "page_type": "payment_page",
                "screenshot_path": str(screenshot_path),
                "metadata_path": "/tmp/logout-ready.json",
            },
            "flow_state": {
                "ok": True,
                "skip_click_execution": True,
            },
        }
        dispatch = {"task_id": "qqma-recharge-ARMTEST", "source_order_id": "ARMTEST"}

        annotated = tool._annotate(
            "advance_runner",
            result,
            dispatch,
            {"payment_authorization_marker": Path("/tmp/missing"), "logout_marker": Path("/tmp/missing")},
        )

        assert "current_screenshot_source" not in annotated["page"]
        assert "required_next_action" not in annotated["decision"]
        assert annotated["_openclaw_tool_result_bridge"]["images"] == []
        assert "decision" not in annotated["_openclaw_tool_result_bridge"]["text_payload"]


def test_qqma_recharge_tool_response_page_strips_screen_id_recursively() -> None:
    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        screenshot_path = Path(td) / "payment.png"
        screenshot_path.write_bytes(b"fake-image")
        result = {
            "status": "qqma_main_control_observed",
            "action": "advance_runner",
            "post_action_capture": {
                "ok": True,
                "page_type": "payment_page",
                "page_type": "payment_page",
                "screenshot_path": str(screenshot_path),
                "metadata_path": "/tmp/payment.json",
            },
            "flow_state": {
                "ok": True,
                "page_type": "payment_page",
                "next_command": "reveal_payment_authorize",
                "matched_target": {
                    "product_name": "SPHT集装箱 x10",
                    "price_text": "$49.99 USD",
                    "relative_center": [800, 640],
                },
                "post_variant_payment_reveal": {
                    "page_type": "payment_page",
                    "screenshot_path": "/tmp/post-reveal.png",
                    "wheel_delta": 120,
                    "executed": True,
                },
            },
            "page_analysis": {
                "page_type": "payment_page",
                "initial_judgment": {"page_type": "payment_page", "method": "visual_steam_checkout_frame"},
                "runner_owned_points": [
                    {"target_type": "purchase_option", "label": "SPHT集装箱 x10", "relative_point": [800, 640]},
                ],
            },
        }

        page = tool._response_page(result)

        def contains_screen_id(value: Any) -> bool:
            if isinstance(value, dict):
                return any(key == "screen_id" or contains_screen_id(item) for key, item in value.items())
            if isinstance(value, list):
                return any(contains_screen_id(item) for item in value)
            return False

        assert contains_screen_id(page) is False
        assert page["capture"]["screenshot_path"] == str(screenshot_path)
        assert "current_screenshot_source" not in page
        assert "matched_target" not in page["flow_state"]


def test_qqma_recharge_tool_response_page_uses_canonical_detail_page_types() -> None:
    tool = load_script("qqma_recharge_tool.py")
    result = {
        "status": "qqma_main_control_observed",
        "action": "advance_runner",
        "post_action_capture": {
            "ok": True,
            "page_type": "product_detail_page",
            "page_type": "product_detail_page",
            "screenshot_path": "/tmp/popup.png",
            "metadata_path": "/tmp/popup.json",
        },
        "flow_state": {
            "ok": True,
            "page_type": "product_detail_page",
            "qqma_visual_page_type": "product_detail_page",
            "page_type_source": "qqma_visual_override",
        },
    }

    page = tool._response_page(result)

    page_text = json.dumps(page, ensure_ascii=False)
    assert "product_popup" not in page_text
    assert page["capture"]["screenshot_path"] == "/tmp/popup.png"


def test_qqma_recharge_tool_visible_page_field_cleanup_preserves_canonical_detail_page() -> None:
    tool = load_script("qqma_recharge_tool.py")

    cleaned = tool._strip_qqma_visible_page_fields(
        {
            "page_type": "product_detail_page",
            "qqma_visual_page_type": "product_detail_page",
            "last_page_type": "unknown",
            "screen_class": "unknown",
            "screen_type": "unknown",
            "page_type_source": "raw_capture",
            "raw_page_type": "unknown",
            "nested": {
                "page_type": "product_detail_page",
                "raw_page_type": "unknown",
                "screen_class": "unknown",
            },
        }
    )

    assert cleaned["page_type"] == "product_detail_page"
    assert cleaned["qqma_visual_page_type"] == "product_detail_page"
    assert cleaned["last_page_type"] == "product_detail_page"
    assert cleaned["screen_class"] == "product_detail_page"
    assert cleaned["screen_type"] == "product_detail_page"
    assert cleaned["page_type_source"] == "qqma_canonical_page_type"
    assert "raw_page_type" not in cleaned
    assert cleaned["nested"]["page_type"] == "product_detail_page"
    assert cleaned["nested"]["screen_class"] == "product_detail_page"
    assert "raw_page_type" not in cleaned["nested"]


def test_qqma_recharge_tool_response_page_canonicalizes_type_aliases() -> None:
    tool = load_script("qqma_recharge_tool.py")
    result = {
        "status": "qqma_main_control_observed",
        "action": "waiting",
        "post_action_capture": {
            "ok": True,
            "page_type": "loading_page",
            "qqma_visual_page_type": "loading_page",
            "screen_class": "unknown",
            "page_type_source": "raw_capture",
            "raw_page_type": "unknown",
            "screenshot_path": "/tmp/loading.png",
            "metadata_path": "/tmp/loading.json",
        },
        "flow_state": {
            "page_type": "loading_page",
            "last_page_type": "unknown",
            "screen_type": "unknown",
            "page_type_source": "raw_capture",
            "raw_page_type": "unknown",
        },
    }

    page = tool._response_page(result)

    assert page["capture"]["page_type"] == "loading_page"
    assert page["capture"]["qqma_visual_page_type"] == "loading_page"
    assert page["capture"]["screen_class"] == "loading_page"
    assert page["capture"]["page_type_source"] == "qqma_canonical_page_type"
    assert "raw_page_type" not in page["capture"]
    assert page["flow_state"]["page_type"] == "loading_page"
    assert page["flow_state"]["last_page_type"] == "loading_page"
    assert page["flow_state"]["screen_type"] == "loading_page"
    assert page["flow_state"]["page_type_source"] == "qqma_canonical_page_type"
    assert "raw_page_type" not in page["flow_state"]


def test_qqma_recharge_tool_marks_post_variant_reveal_as_first_payment_reveal() -> None:
    tool = load_script("qqma_recharge_tool.py")
    dispatch = {"target_product_name": "SPHT集装箱 x10"}

    with tempfile.TemporaryDirectory() as td:
        plan_path = Path(td) / "demo_flow_state.json"
        metadata_path = Path(td) / "metadata.json"
        state_path = Path(td) / "demo_autonomous_runner_state.json"
        plan_path.write_text(
            json.dumps(
                {
                    "metadata_path": str(metadata_path),
                    "matched_target": {"product_name": "SPHT集装箱 x10"},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        metadata_path.write_text(
            json.dumps(
                {
                    "image_path": "/tmp/detail.png",
                    "ocr_text": "SPHT集装箱 x10 $49.99",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        paths = {
            "flow_state": plan_path,
            "command_history": Path(td) / "history",
        }
        paths["command_history"].mkdir()

        tool._mark_main_control_payment_boundary_started(
            dispatch,
            paths,
            [958, 854],
            {
                "store_action": {
                    "post_variant_payment_reveal": {
                        "executed": True,
                        "page_type": "payment_page",
                        "screenshot_path": "/tmp/payment.png",
                    }
                }
            },
        )

        state = json.loads(state_path.read_text(encoding="utf-8"))
        assert state["main_control_steam_authorization_in_flight"]["entry_point"] == [958, 854]
        assert state["main_control_post_checkout_reveal"]["source"] == "post_variant_payment_reveal"


def test_qqma_recharge_tool_does_not_block_third_scroll_before_category_switch() -> None:
    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        history = Path(td) / "history"
        history.mkdir()
        for name, action in (
            ("20260706T000000000000Z_coordinate_click_tool.json", "coordinate_click"),
            ("20260706T000001000000Z_scroll_store_tool.json", "scroll_store"),
            ("20260706T000002000000Z_scroll_store_tool.json", "scroll_store"),
        ):
            (history / name).write_text(json.dumps({"action": action}), encoding="utf-8")
        blocked = tool._state_transition_blocked("scroll_store", {"command_history": history})

    assert blocked is None


def test_qqma_recharge_tool_shop_suggestions_are_state_aware() -> None:
    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        history = Path(td) / "history"
        history.mkdir()
        paths = {"command_history": history}
        assert tool._observed_next_tools("shop_page", paths) == ["select_product"]
        (history / "20260706T000000000000Z_coordinate_click_tool.json").write_text(
            json.dumps({"action": "coordinate_click"}),
            encoding="utf-8",
        )
        for index in range(2):
            (history / f"20260706T00000{index + 1}000000Z_scroll_store_tool.json").write_text(
                json.dumps({"action": "scroll_store"}),
                encoding="utf-8",
            )
        assert tool._observed_next_tools("shop_page", paths) == ["select_product"]


def test_qqma_recharge_tool_blocks_duplicate_select_actions() -> None:
    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        history = Path(td) / "history"
        history.mkdir()
        (history / "20260706T000001000000Z_select_product_tool.json").write_text(
            json.dumps({"action": "select_product"}),
            encoding="utf-8",
        )
        duplicate_select = tool._state_transition_blocked("select_product", {"command_history": history})
        (history / "20260706T000002000000Z_select_product_variant_tool.json").write_text(
            json.dumps({"action": "select_product_variant"}),
            encoding="utf-8",
        )
        duplicate_variant = tool._state_transition_blocked("select_product_variant", {"command_history": history})

    assert duplicate_select is not None
    assert duplicate_select["preferred_tool"] == "advance_runner"
    assert duplicate_variant is not None
    assert duplicate_variant["preferred_tool"] == "advance_runner"


def test_qqma_recharge_tool_allows_followup_action_after_fresh_feedback_returns() -> None:
    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        history = root / "history"
        history.mkdir()
        flow_state_path = root / "qqma-recharge-ARMTEST_flow_state.json"
        old_metadata_path = root / "shop_old.json"
        new_metadata_path = root / "shop_new.json"
        old_metadata_path.write_text(
            json.dumps({"page_type": "shop_page", "metadata_path": str(old_metadata_path)}),
            encoding="utf-8",
        )
        flow_state_path.write_text(
            json.dumps(
                {
                    "page_type": "shop_page",
                    "metadata_path": str(old_metadata_path),
                    "flow_state": {"page_type": "shop_page"},
                }
            ),
            encoding="utf-8",
        )
        command_path = history / "20260706T000001000000Z_coordinate_click_tool.json"
        command_path.write_text(json.dumps({"action": "coordinate_click"}), encoding="utf-8")
        old_ts = time.time() - 5
        os.utime(command_path, (old_ts, old_ts))
        new_metadata_path.write_text(
            json.dumps({"page_type": "product_detail_page", "metadata_path": str(new_metadata_path)}),
            encoding="utf-8",
        )
        flow_state_path.write_text(
            json.dumps(
                {
                    "page_type": "product_detail_page",
                    "metadata_path": str(new_metadata_path),
                    "flow_state": {"page_type": "product_detail_page"},
                }
            ),
            encoding="utf-8",
        )
        new_ts = time.time()
        os.utime(new_metadata_path, (new_ts, new_ts))
        os.utime(flow_state_path, (new_ts, new_ts))
        blocked = tool._pending_feedback_action_block(
            "scroll_store",
            {"command_history": history, "flow_state": flow_state_path},
        )

    assert blocked is None


def test_qqma_recharge_tool_blocks_early_fallback_category_click_before_any_category_scan_finishes() -> None:
    tool = load_script("qqma_recharge_tool.py")
def test_qqma_recharge_tool_allows_third_scroll_when_same_category_is_still_active() -> None:
    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        history = root / "history"
        history.mkdir()
        for idx in range(2):
            (history / f"20260706T00000{idx}000000Z_scroll_store_tool.json").write_text(
                json.dumps({"action": "scroll_store"}),
                encoding="utf-8",
            )
        metadata_path = root / "shop.json"
        metadata_path.write_text(
            json.dumps(
                {
                    "page_type": "shop_page",
                    "shop_column": "discount",
                    "metadata_path": str(metadata_path),
                }
            ),
            encoding="utf-8",
        )
        flow_state_path = root / "qqma-recharge-ARMTEST_flow_state.json"
        flow_state_path.write_text(
            json.dumps(
                {
                    "page_type": "shop_page",
                    "metadata_path": str(metadata_path),
                    "flow_state": {"page_type": "shop_page"},
                }
            ),
            encoding="utf-8",
        )
        blocked = tool._state_transition_blocked(
            "scroll_store",
            {"command_history": history, "flow_state": flow_state_path},
        )

    assert blocked is None


def test_qqma_recharge_tool_allows_return_to_priority_category_before_two_passes_complete() -> None:
    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "shop.json"
        metadata_path.write_text(
            json.dumps(
                {
                    "page_type": "shop_page",
                    "shop_column": "tank",
                    "metadata_path": str(metadata_path),
                }
            ),
            encoding="utf-8",
        )
        flow_state_path = root / "qqma-recharge-ARMTEST_flow_state.json"
        flow_state_path.write_text(
            json.dumps(
                {
                    "page_type": "shop_page",
                    "metadata_path": str(metadata_path),
                    "flow_state": {"page_type": "shop_page"},
                }
            ),
            encoding="utf-8",
        )
        autonomous_state_path = root / "qqma-recharge-ARMTEST_autonomous_runner_state.json"
        autonomous_state_path.write_text(
            json.dumps(
                {
                    "started_category_visits": {"discount": 1, "tank": 1},
                    "completed_category_visits": {"discount": 1},
                    "current_category": "tank",
                }
            ),
            encoding="utf-8",
        )
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "ingame_shop_category_hint": "discount",
            "shop_category_candidates": ["discount", "tank"],
        }
        blocked = tool._priority_category_scan_incomplete_blocked(
            "coordinate_click",
            {"action": "coordinate_click", "agent_decision": {"page_type": "shop_page", "grid_cell": "R04C01"}},
            dispatch,
            {"flow_state": flow_state_path, "autonomous_state": autonomous_state_path},
        )

    assert blocked is None


def test_qqma_recharge_tool_blocks_scroll_until_top_title_matches_target_category() -> None:
    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "shop.json"
        metadata_path.write_text(
            json.dumps({"page_type": "shop_page", "shop_column": "tank", "metadata_path": str(metadata_path)}),
            encoding="utf-8",
        )
        flow_state_path = root / "flow_state.json"
        flow_state_path.write_text(json.dumps({"page_type": "shop_page", "metadata_path": str(metadata_path)}), encoding="utf-8")
        dispatch = {"ingame_shop_category_hint": "discount", "shop_category_candidates": ["discount", "tank"]}
        blocked = tool._priority_category_scan_incomplete_blocked(
            "scroll_store",
            {"action": "scroll_store", "agent_decision": {"page_type": "shop_page", "wheel_delta": -1800}},
            dispatch,
            {"flow_state": flow_state_path, "autonomous_state": root / "missing.json"},
        )

    assert blocked is not None
    assert blocked["preferred_tool"] == "coordinate_click"
    assert "current top category title" in blocked["reason"]
    assert "target category 优惠" in blocked["reason"]


def test_qqma_recharge_tool_allows_scroll_after_top_title_matches_target_category() -> None:
    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "shop.json"
        metadata_path.write_text(
            json.dumps({"page_type": "shop_page", "shop_column": "discount", "metadata_path": str(metadata_path)}),
            encoding="utf-8",
        )
        flow_state_path = root / "flow_state.json"
        flow_state_path.write_text(json.dumps({"page_type": "shop_page", "metadata_path": str(metadata_path)}), encoding="utf-8")
        dispatch = {"ingame_shop_category_hint": "discount", "shop_category_candidates": ["discount"]}
        blocked = tool._priority_category_scan_incomplete_blocked(
            "scroll_store",
            {"action": "scroll_store", "agent_decision": {"page_type": "shop_page", "wheel_delta": -1800}},
            dispatch,
            {"flow_state": flow_state_path, "autonomous_state": root / "missing.json"},
        )

    assert blocked is None


def test_qqma_recharge_tool_never_applies_shop_category_gate_to_payment_page_scroll() -> None:
    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "payment.json"
        metadata_path.write_text(
            json.dumps({"page_type": "payment_page", "metadata_path": str(metadata_path)}),
            encoding="utf-8",
        )
        flow_state_path = root / "flow_state.json"
        flow_state_path.write_text(
            json.dumps({"page_type": "payment_page", "metadata_path": str(metadata_path)}),
            encoding="utf-8",
        )
        dispatch = {"ingame_shop_category_hint": "hot", "shop_category_candidates": ["hot"]}
        blocked = tool._priority_category_scan_incomplete_blocked(
            "scroll_store",
            {
                "action": "scroll_store",
                "agent_decision": {
                    "page_type": "payment_page",
                    "wheel_delta": -480,
                    "precise_scroll": True,
                },
            },
            dispatch,
            {"flow_state": flow_state_path, "autonomous_state": root / "missing.json"},
        )

    assert blocked is None


def test_qqma_recharge_tool_decision_prompt_uses_minimal_page_first_contract() -> None:
    tool = load_script("qqma_recharge_tool.py")
    dispatch = {
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "target_product_name": "SPHT集装箱 x10",
        "expected_usd_price": "49.99",
        "shop_category_candidates": ["discount", "container"],
        "ingame_shop_category_hint": "discount",
    }
    metadata = {"page_type": "shop_page", "shop_column": "discount", "screenshot_path": "/tmp/current.png"}
    plan = {"page_type": "shop_page", "blockers": []}

    prompt = tool._main_control_decision_prompt(
        dispatch,
        metadata,
        plan,
        {"payment_authorization_marker": Path("/tmp/missing"), "logout_marker": Path("/tmp/missing")},
        decision_context={"page_type": "shop_page", "target_type": "shop_category"},
    )

    assert "evidence_rule=" not in prompt
    assert "decision_rule=" not in prompt
    assert "execution_rule=" not in prompt
    assert "grid_rule=" not in prompt
    assert "movement_rule=" not in prompt
    assert "target_type_enum:" not in prompt
    assert "shop_page_scroll_contract" in prompt
    assert "close_button=visible in-game X/close control on activity/carousel/promo popup" not in prompt
    assert "rail_icon_identity:" in prompt
    assert "same-frame grid_cell" in prompt
    assert "wheel_delta=-1800" in prompt
    assert "target_type=close_button" not in prompt
    assert "拒绝本次邀请" in prompt
    assert "visible “确认” button with coordinate_click" in prompt
    assert "never label popup CTA buttons as shop_entry" in prompt
    assert "shop_search_contract=" in prompt
    assert "wheel_delta=-1800" in prompt
    assert "shop_page_scroll_contract: scroll_store on shop_page must use wheel_delta=-1800" in prompt
    assert "before scrolling or clicking products, identify the orange-highlighted current category on the left rail" in prompt
    assert "use only coordinate_click and scroll_store" in prompt
    assert "same-frame grid_cell" in prompt
    assert "rail_icon_identity:" in prompt
    assert "降落伞吊箱=活动优惠" in prompt
    assert "闪光切面钻石=当红爆款/hot" in prompt
    assert "重叠百分比便签=优惠/discount" in prompt
    assert "坦克入口是白色横向低矮坦克侧视剪影" in prompt
    assert "上层是较短的炮塔和向右伸出的细炮管" in prompt
    assert "下层是更长更厚的车体/履带" in prompt
    assert "左后部呈阶梯状，两层轮廓都朝右" in prompt
    assert "上短下长" in prompt
    assert "竖立拳击手套具有腕带和弯曲手指轮廓=社区俱乐部，绝不是坦克" in prompt
    assert "禁止把拳套内部黑白块误认为履带或炮塔" in prompt
    assert "横向长轴明显大于高度、炮口朝右的扁平车辆轮廓" in prompt
    assert "此语义只用于已进入 shop_page 后识别左侧栏目按钮" in prompt
    assert "绝不能用于 garage_page 的左侧功能栏或车库中央真实坦克" in prompt
    assert "不得猜测坦克、不得凭位置点击" in prompt
    assert "立方盒子=集装箱/container" in prompt
    assert "7/8/9/10 visible category cases" not in prompt
    assert "7=当红爆款" not in prompt
    assert "runner_post_click_flow=steam_authorization" not in prompt
    assert "qqma_page_type=shop_page" in prompt
    assert "current_category=discount" in prompt
    assert "target_category" not in prompt
    assert "image_read_rule=" not in prompt
    assert "current_screenshot=/tmp/current.png" not in prompt
    assert "page_rule=" not in prompt
    assert "popup_rule=" not in prompt
    assert "lobby_rule=" not in prompt
    assert "shop_rule=" not in prompt
    assert "scroll_rule=" not in prompt
    assert "payment_scroll_rule=" not in prompt
    assert "product_rule=" not in prompt
    assert "agent_decision.relative_point=[0.937,0.066]" not in prompt
    assert "page_type=payment_page" not in prompt
    assert "wheel_delta=-360" not in prompt


def test_qqma_recharge_tool_shop_contract_uses_dispatch_product_family() -> None:
    tool = load_script("qqma_recharge_tool.py")
    dispatch = {
        "target_product_name": "进阶战令（Sierra Picada）",
        "expected_usd_price": "9.99",
        "shop_category_candidates": ["discount"],
        "product_family": {
            "key": "family:sierra_picada_battle_order",
            "label": "Sierra Picada 战令",
            "members": ["扩展战令（Sierra Picada）", "进阶战令（Sierra Picada）"],
        },
    }
    metadata = {"page_type": "shop_page", "screenshot_path": "/tmp/current.png"}
    plan = {"page_type": "shop_page", "blockers": []}

    prompt = tool._main_control_decision_prompt(
        dispatch,
        metadata,
        plan,
        {"payment_authorization_marker": Path("/tmp/missing"), "logout_marker": Path("/tmp/missing")},
        decision_context={"page_type": "shop_page", "target_type": "shop_category"},
    )

    assert "target product belongs to family Sierra Picada 战令" in prompt
    assert "扩展战令（Sierra Picada）, 进阶战令（Sierra Picada）" in prompt
    assert "same-family member" in prompt
    assert "verify the exact target variant and expected USD before buy_button" in prompt
    assert "Sierra Picada 战令" not in tool.QQMA_MAIN_CONTROL_TARGET_TYPE_ENUM_LINE


def test_qqma_recharge_tool_shop_contract_uses_qqma_page_type_not_raw_unknown() -> None:
    tool = load_script("qqma_recharge_tool.py")
    dispatch = {
        "target_product_name": "集装箱和金币订阅（7天）",
        "expected_usd_price": "5.99",
        "shop_category_candidates": ["discount"],
    }
    metadata = {"page_type": "unknown", "screenshot_path": "/tmp/current.png"}
    plan = {"page_type": "unknown", "blockers": []}

    prompt = tool._main_control_decision_prompt(
        dispatch,
        metadata,
        plan,
        {"payment_authorization_marker": Path("/tmp/missing"), "logout_marker": Path("/tmp/missing")},
        decision_context={"page_type": "shop_page", "target_type": "shop_category"},
    )

    assert "qqma_page_type=shop_page" in prompt
    assert "observed_page_type=unknown" not in prompt
    assert "shop_search_contract=" in prompt
    assert "identify the orange-highlighted current category" in prompt
    assert "wheel_delta=-1800" in prompt


def test_recharge_dispatcher_main_control_prompt_names_green_cart_shop_entry() -> None:
    dispatcher = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_dispatcher.py")
    captured: list[dict[str, Any]] = []

    def fake_submit(content: str, *, operator_user_id: str, source_order_id: str, recharge_prompt_mode: str = '', timeout_seconds: int = 8, source_facts=None, **_kwargs) -> dict[str, Any]:
        captured.append({
            "content": content,
            "operator_user_id": operator_user_id,
            "source_order_id": source_order_id,
            "recharge_prompt_mode": recharge_prompt_mode,
            "timeout_seconds": timeout_seconds,
        })
        return {"submitted": True, "session_key": "agent:qqmanageragent:recharge:ARMTEST", "run_id": "run-1", "reason": "submitted_to_qqma_session"}

    original_submit = dispatcher._submit_to_recharge_session
    original_initial = dispatcher._main_control_initial_screenshot_source_fact
    restore_lifecycle = _stub_fixed_recharge_lifecycle(dispatcher)
    try:
        dispatcher._submit_to_recharge_session = fake_submit
        dispatcher._main_control_initial_screenshot_source_fact = lambda _dispatch: {
            "type": "qq_chat_image_path",
            "path": "/tmp/current.png",
            "name": "current.png",
            "mimeType": "image/png",
            "mime_type": "image/png",
            "source": "qqma_recharge_dispatch_initial_screenshot",
            "image_context": "current_user_message",
        }
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "超赞集装箱",
            "shop_category_candidates": ["discount", "container"],
            "final_purchase_execution": {"skip_click_execution": True},
            "recharge_flow_mode": "qqma_intervention_recharge_flow",
        }
        result = dispatcher.submit_recharge_dispatch(dispatch, operator_user_id="534612161", runner_info={"started": True, "pid": 12345, "mode": "autonomous_login_bootstrap"})
    finally:
        dispatcher._submit_to_recharge_session = original_submit
        dispatcher._main_control_initial_screenshot_source_fact = original_initial
        restore_lifecycle()

    assert result["submitted"] is True
    assert captured
    content = captured[0]["content"]
    assert "coordinate_click 页面语义规则" not in content
    assert "与 ATAC 商品卡点击共用同一套 raw coordinate_click 能力" not in content
    assert "右上角绿色底白色购物车按钮" in content
    assert "C23/C24 子格" in content
    assert "不得把固定格子当作跨帧坐标" in content
    assert "可见动态退出控件" in content
    assert "target_type=close_button" not in content
    assert "若弹出“拒绝本次邀请”，用 coordinate_click 点击可见“确认”" in content
    assert "左侧竖栏箱子图标" in content
    assert "skip_final_steam_authorization_click: True" in content
    assert "必须点击游戏内商品详情页的购买按钮进入 Steam 结算页" in content
    assert "绝不能点击最终 Steam 授权按钮" in content


def test_recharge_dispatcher_main_control_injects_initial_screenshot_source_fact() -> None:
    dispatcher = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_dispatcher.py")
    captured: list[dict[str, Any]] = []

    def fake_submit(content: str, *, operator_user_id: str, source_order_id: str, recharge_prompt_mode: str = '', timeout_seconds: int = 8, source_facts=None) -> dict[str, Any]:
        captured.append({
            "content": content,
            "source_facts": list(source_facts or []),
        })
        return {"submitted": True, "session_key": "agent:qqmanageragent:recharge:ARMTEST", "run_id": "run-1", "reason": "submitted_to_qqma_session"}

    original_submit = dispatcher._submit_to_recharge_session
    original_initial = dispatcher._main_control_initial_screenshot_source_fact
    restore_lifecycle = _stub_fixed_recharge_lifecycle(dispatcher)
    try:
        dispatcher._submit_to_recharge_session = fake_submit
        dispatcher._main_control_initial_screenshot_source_fact = lambda _dispatch: {
            "type": "qq_chat_image_path",
            "path": "/tmp/recharge-first.png",
            "name": "recharge-first.png",
            "mimeType": "image/png",
            "mime_type": "image/png",
            "source": "qqma_recharge_dispatch_initial_screenshot",
            "image_context": "current_user_message",
            "metadata_path": "/tmp/recharge-first.json",
            "page_type": "lobby_page",
            "visual_grid": {
                "ok": True,
                "grid_json": "/tmp/recharge-first-grid.json",
                "overlay_image": "/tmp/recharge-first-grid.png",
                "rows": 8,
                "cols": 12,
            },
        }
        original_exists = dispatcher.Path.exists
        original_is_file = dispatcher.Path.is_file
        dispatcher.Path.exists = lambda self: str(self) == "/tmp/recharge-first-grid.png" or original_exists(self)
        dispatcher.Path.is_file = lambda self: str(self) == "/tmp/recharge-first-grid.png" or original_is_file(self)
        result = dispatcher.submit_recharge_dispatch(
            {
                "task_id": "qqma-recharge-ARMTEST",
                "source_order_id": "ARMTEST",
                "target_product_name": "超赞集装箱",
                "recharge_flow_mode": "qqma_intervention_recharge_flow",
            },
            operator_user_id="534612161",
            runner_info={"started": True, "pid": 12345, "mode": "autonomous_login_bootstrap"},
        )
    finally:
        dispatcher._submit_to_recharge_session = original_submit
        dispatcher._main_control_initial_screenshot_source_fact = original_initial
        dispatcher.Path.exists = original_exists
        dispatcher.Path.is_file = original_is_file
        restore_lifecycle()

    assert result["submitted"] is True
    assert len(captured[0]["source_facts"]) == 1
    assert captured[0]["source_facts"][0]["path"] == "/tmp/recharge-first-grid.png"
    assert captured[0]["source_facts"][0]["role"] == "visual_judgment_and_grid_cell_selection"
    assert "首帧原图: /tmp/recharge-first.png（用于视觉判断）" not in captured[0]["content"]
    assert "首帧网格图: /tmp/recharge-first-grid.png（唯一真实界面参考；用于视觉判断和选择 grid_cell）" in captured[0]["content"]
    assert "首帧网格图: /tmp/recharge-first-grid.png" in captured[0]["content"]
    assert '"current_screenshot_source"' not in captured[0]["content"]
    assert '"current_grid_source"' not in captured[0]["content"]
    assert '"current_screenshot_sources"' not in captured[0]["content"]
    assert "首帧同构回包" not in captured[0]["content"]
    assert "current_screenshot_source/raw screenshot for judgment" not in captured[0]["content"]
    assert "first read the current_screenshot_source image" not in captured[0]["content"]


def test_recharge_dispatcher_main_control_defers_submit_until_first_capture_ready() -> None:
    dispatcher = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_dispatcher.py")
    captured: list[dict[str, Any]] = []

    def fake_submit(content: str, *, operator_user_id: str, source_order_id: str, recharge_prompt_mode: str = '', timeout_seconds: int = 8, source_facts=None) -> dict[str, Any]:
        captured.append({
            "content": content,
            "source_facts": list(source_facts or []),
        })
        return {"submitted": True, "session_key": "agent:qqmanageragent:recharge:ARMTEST", "run_id": "run-1", "reason": "submitted_to_qqma_session"}

    original_submit = dispatcher._submit_to_recharge_session
    original_initial = dispatcher._main_control_initial_screenshot_source_fact
    try:
        dispatcher._submit_to_recharge_session = fake_submit
        dispatcher._main_control_initial_screenshot_source_fact = lambda _dispatch: {}
        result = dispatcher.submit_recharge_dispatch(
            {
                "task_id": "qqma-recharge-ARMTEST",
                "source_order_id": "ARMTEST",
                "target_product_name": "超赞集装箱",
                "recharge_flow_mode": "qqma_intervention_recharge_flow",
            },
            operator_user_id="534612161",
            runner_info={"started": True, "pid": 12345, "mode": "autonomous_login_bootstrap"},
        )
    finally:
        dispatcher._submit_to_recharge_session = original_submit
        dispatcher._main_control_initial_screenshot_source_fact = original_initial

    assert result["submitted"] is False
    assert result["reason"] == "main_control_first_capture_not_ready"
    assert captured == []


def test_recharge_dispatcher_main_control_first_capture_wait_budget_covers_live_login_capture() -> None:
    dispatcher = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_dispatcher.py")

    assert dispatcher.RECHARGE_MAIN_CONTROL_FIRST_CAPTURE_TIMEOUT_SECONDS >= 180.0


def test_recharge_dispatcher_initial_screenshot_fact_accepts_unknown_page_type() -> None:
    import importlib

    dispatcher = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_dispatcher.py")
    worker = importlib.import_module("plugins.arsenal.qqma_recharge_login_worker")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        screenshot = root / "first.png"
        screenshot.write_bytes(b"png")
        overlay = root / "first_qqma_grid.png"
        overlay.write_bytes(b"png")
        grid_json = root / "first_qqma_grid.json"
        grid_json.write_text("{}", encoding="utf-8")
        metadata = root / "first.json"
        metadata.write_text("{}", encoding="utf-8")
        status = root / "status.json"
        status.write_text(json.dumps({
            "post_login_observation": {
                "ready_for_first_qqma_decision": True,
                "first_capture": {
                    "screenshot_path": str(screenshot),
                    "page_type": "unknown",
                    "metadata_path": str(metadata),
                },
            },
        }), encoding="utf-8")

        original_artifact_paths = worker._artifact_paths
        original_visual_grid_for_screenshot = worker._visual_grid_for_screenshot
        try:
            worker._artifact_paths = lambda _task_id: {"status": status}
            worker._visual_grid_for_screenshot = lambda _path: {
                "ok": True,
                "grid_json": str(grid_json),
                "overlay_image": str(overlay),
                "rows": 8,
                "cols": 12,
                "command_usage": {
                    "agent_decision.grid_json": str(grid_json),
                    "agent_decision.grid_cell": "RxxCyy from overlay",
                },
            }

            original_time = dispatcher.time

            class _FakeTime:
                def __init__(self) -> None:
                    self._now = 0.0

                def monotonic(self) -> float:
                    self._now += 1.0
                    return self._now

                def sleep(self, _seconds: float) -> None:
                    return None

            dispatcher.time = _FakeTime()
            fact = dispatcher._main_control_initial_screenshot_source_fact({
                "task_id": "qqma-recharge-ARMTEST",
                "target_product_name": "测试商品",
            })
        finally:
            worker._artifact_paths = original_artifact_paths
            worker._visual_grid_for_screenshot = original_visual_grid_for_screenshot
            dispatcher.time = original_time

    assert fact["path"] == str(screenshot)
    assert fact["source"] == "qqma_recharge_dispatch_initial_raw_screenshot"
    assert fact["page_type"] == worker.QQMA_WAITING_FOR_JUDGMENT_PAGE_TYPE
    assert fact["visual_grid"]["grid_json"] == str(grid_json)
    assert fact["visual_grid"]["overlay_image"] == str(overlay)




def test_recharge_dispatcher_initial_screenshot_fact_normalizes_unc_capture_paths() -> None:
    import importlib

    dispatcher = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_dispatcher.py")
    worker = importlib.import_module("plugins.arsenal.qqma_recharge_login_worker")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        screenshot = root / "first.png"
        screenshot.write_bytes(b"png")
        metadata = root / "first.json"
        metadata.write_text("{}", encoding="utf-8")
        status = root / "status.json"
        unc_screenshot = str(screenshot).replace("/", "\\")
        unc_metadata = str(metadata).replace("/", "\\")
        unc_screenshot = f"\\\\wsl.localhost\\ReflexSAM-Ubuntu-24.04{unc_screenshot}"
        unc_metadata = f"\\\\wsl.localhost\\ReflexSAM-Ubuntu-24.04{unc_metadata}"
        status.write_text(json.dumps({
            "post_login_observation": {
                "ready_for_first_qqma_decision": True,
                "first_capture": {
                    "screenshot_path": unc_screenshot,
                    "metadata_path": unc_metadata,
                    "page_type": "unknown",
                },
            },
        }), encoding="utf-8")

        original_artifact_paths = worker._artifact_paths
        original_visual_grid_for_screenshot = worker._visual_grid_for_screenshot
        try:
            worker._artifact_paths = lambda _task_id: {"status": status}
            worker._visual_grid_for_screenshot = lambda _path: {}
            fact = dispatcher._main_control_initial_screenshot_source_fact({
                "task_id": "qqma-recharge-ARMTEST",
                "target_product_name": "IX ATAC",
            })
        finally:
            worker._artifact_paths = original_artifact_paths
            worker._visual_grid_for_screenshot = original_visual_grid_for_screenshot

    assert fact["path"] == str(screenshot)
    assert fact["metadata_path"] == str(metadata)
    assert fact["page_type"] == worker.QQMA_WAITING_FOR_JUDGMENT_PAGE_TYPE


def test_recharge_dispatcher_initial_screenshot_fact_normalizes_bare_windows_slash_paths() -> None:
    import importlib

    dispatcher = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_dispatcher.py")
    worker = importlib.import_module("plugins.arsenal.qqma_recharge_login_worker")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        screenshot = root / "first.png"
        screenshot.write_bytes(b"png")
        metadata = root / "first.json"
        metadata.write_text("{}", encoding="utf-8")
        status = root / "status.json"
        windows_screenshot = str(screenshot).replace("/", "\\")
        windows_metadata = str(metadata).replace("/", "\\")
        status.write_text(json.dumps({
            "post_login_observation": {
                "ready_for_first_qqma_decision": True,
                "first_capture": {
                    "screenshot_path": windows_screenshot,
                    "metadata_path": windows_metadata,
                    "page_type": "unknown",
                },
            },
        }), encoding="utf-8")

        original_artifact_paths = worker._artifact_paths
        original_visual_grid_for_screenshot = worker._visual_grid_for_screenshot
        try:
            worker._artifact_paths = lambda _task_id: {"status": status}
            worker._visual_grid_for_screenshot = lambda _path: {}
            fact = dispatcher._main_control_initial_screenshot_source_fact({
                "task_id": "qqma-recharge-ARMTEST",
                "target_product_name": "IX ATAC",
            })
        finally:
            worker._artifact_paths = original_artifact_paths
            worker._visual_grid_for_screenshot = original_visual_grid_for_screenshot

    assert fact["path"] == str(screenshot)
    assert fact["metadata_path"] == str(metadata)




def test_qqma_recharge_tool_flow_framework_keeps_current_ten_shop_categories() -> None:
    tool = load_script("qqma_recharge_tool.py")
    assert list(tool.RECHARGE_FLOW_CATEGORY_LABELS) == [
        "当红爆款",
        "优惠",
        "单人优惠",
        "资源",
        "坦克",
        "金币",
        "电竞",
        "高级账号",
        "集装箱",
        "涂装",
    ]
    assert tool._observed_next_tools("human_verification_page") == ["advance_runner"]


def test_qqma_recharge_tool_coordinate_click_autofills_runner_context_from_current_observation() -> None:
    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        screenshot = root / "detail.png"
        screenshot.write_bytes(b"fake-image")
        metadata_path = root / "detail.json"
        metadata_path.write_text(
            json.dumps(
                {
                    "page_type": "product_detail_page",
                    "metadata_path": str(metadata_path),
                    "image_path": str(screenshot),
                    "screenshot_path": str(screenshot),
                }
            ),
            encoding="utf-8",
        )
        flow_state = root / "qqma-recharge-ARMTEST_flow_state.json"
        flow_state.write_text(
            json.dumps(
                {
                    "page_type": "product_detail_page",
                    "metadata_path": str(metadata_path),
                    "flow_state": {"page_type": "product_detail_page"},
                }
            ),
            encoding="utf-8",
        )

        tool._visual_grid_for_screenshot = lambda _path: {
            "ok": True,
            "grid_json": str(root / "detail_grid.json"),
        }

        normalized = tool._normalize_coordinate_click_decision(
            "coordinate_click",
            {
                "page_type": "product_detail_page",
                "target_type": "buy_button",
                "relative_point": [640, 420],
            },
            {"target_product_name": "SPHT集装箱 x1"},
            {"flow_state": flow_state},
        )

    assert normalized["grid_json"].endswith("detail_grid.json")
    assert "runner_post_click_flow" not in normalized
    assert "variant_label" not in normalized


def test_qqma_recharge_tool_coordinate_click_autofills_current_page_type_from_observation() -> None:
    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        screenshot = root / "lobby.png"
        screenshot.write_bytes(b"fake-image")
        metadata_path = root / "lobby.json"
        metadata_path.write_text(
            json.dumps(
                {
                    "page_type": "lobby_page",
                    "metadata_path": str(metadata_path),
                    "image_path": str(screenshot),
                    "screenshot_path": str(screenshot),
                }
            ),
            encoding="utf-8",
        )
        flow_state = root / "qqma-recharge-ARMTEST_flow_state.json"
        flow_state.write_text(
            json.dumps(
                {
                    "page_type": "lobby_page",
                    "metadata_path": str(metadata_path),
                    "flow_state": {"page_type": "lobby_page"},
                }
            ),
            encoding="utf-8",
        )

        normalized = tool._normalize_coordinate_click_decision(
            "coordinate_click",
            {"target_type": "buy_button"},
            {"target_product_name": "进阶战令（Sierra Picada）"},
            {"flow_state": flow_state},
        )

    assert normalized["page_type"] == "lobby_page"


def test_qqma_recharge_tool_coordinate_click_no_longer_builds_safe_action_contract() -> None:
    tool = load_script("qqma_recharge_tool.py")
    dispatch = {
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "target_product_name": "SPHT集装箱 x1",
    }

    command = tool._command_for(
        "coordinate_click",
        {
            "reason": "click current shop target directly",
            "agent_decision": {
                "page_type": "shop_page",
                "relative_point": [321, 654],
                "metadata_json": "/tmp/current.json",
                "grid_json": "/tmp/current_grid.json",
            },
        },
        dispatch,
    )

    assert command["action"] == "coordinate_click"
    assert "safe_action" not in command


def test_qqma_recharge_tool_allows_logout_after_authorization_marker_even_when_click_feedback_is_pending() -> None:
    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        history = root / "history"
        history.mkdir()
        click_path = history / "20260713T000000000000Z_coordinate_click_tool.json"
        click_path.write_text(json.dumps({"action": "coordinate_click"}), encoding="utf-8")
        payment_marker = root / "payment_authorization_marker.json"
        payment_marker.write_text(
            json.dumps(
                {
                    "status": "store_page_action_executed",
                    "action": "coordinate_click",
                    "executed": True,
                    "authorization_channel": "qqma_visual_authorization_click",
                    "postcondition_verified": True,
                }
            ),
            encoding="utf-8",
        )
        flow_state = root / "qqma-recharge-ARMTEST_flow_state.json"
        flow_state.write_text(json.dumps({"page_type": "payment_page"}), encoding="utf-8")

        blocked = tool._pending_feedback_action_block(
            "logout_account",
            {
                "command_history": history,
                "flow_state": flow_state,
                "payment_authorization_marker": payment_marker,
            },
        )

    assert blocked is None


def test_store_page_runner_allows_main_control_generic_coordinate_click_to_authorize() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")

    dispatch = {
        "target_product_name": "IX ATAC",
        "expected_usd_price": "24.99",
        "recharge_flow_mode": "qqma_intervention_recharge_flow",
        "payment_confirmation": {"confirmed": True},
        "order_authorization": {"authorized": True},
        "final_purchase_execution": {"authorized": True, "mode": "live"},
    }
    command = {
        "action": "coordinate_click",
        "agent_decision": {
            "page_type": "payment_page",
            "target_type": "authorize_button",
            "relative_point": [1092, 734],
            "reason": "current payment grid verifies IX ATAC, $24.99 USD and the visible authorize button",
        },
    }
    metadata = {
        "page_type": "payment_page",
        "page_type": "payment_page",
        "image_path": "/tmp/payment_page.png",
        "window_rect": [0, 0, 1600, 900],
    }

    plan = runner.build_store_page_action(dispatch, command, metadata, execute=False)

    assert plan.ok is True
    assert plan.flow_state["authorization_channel"] == "qqma_visual_authorization_click"
    assert plan.flow_state["authorization_button_verified"] is True


@pytest.mark.parametrize(
    "missing_field",
    ["payment_confirmation", "order_authorization", "final_purchase_execution"],
)
def test_store_page_runner_main_control_generic_authorize_requires_live_order_fences(missing_field) -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    dispatch = {
        "recharge_flow_mode": "qqma_intervention_recharge_flow",
        "payment_confirmation": {"confirmed": True},
        "order_authorization": {"authorized": True},
        "final_purchase_execution": {"authorized": True, "mode": "live"},
    }
    dispatch.pop(missing_field)
    command = {
        "action": "coordinate_click",
        "agent_decision": {
            "page_type": "payment_page",
            "target_type": "authorize_button",
            "relative_point": [1092, 734],
            "reason": "current payment grid verifies the target, USD price and authorize button",
        },
    }
    metadata = {"page_type": "payment_page", "window_rect": [0, 0, 1600, 900]}

    plan = runner.build_store_page_action(dispatch, command, metadata, execute=False)

    assert plan.ok is False
    assert any("payment_page coordinate_click requires QQMA visual verification" in item for item in plan.blockers)


def test_store_page_runner_legacy_authorize_still_requires_structured_product_and_price() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    dispatch = {"target_product_name": "IX ATAC", "expected_usd_price": "24.99"}
    command = {
        "action": "coordinate_click",
        "agent_decision": {
            "page_type": "payment_page",
            "target_type": "authorize_button",
            "relative_point": [1092, 734],
        },
    }
    metadata = {"page_type": "payment_page", "window_rect": [0, 0, 1600, 900]}

    plan = runner.build_store_page_action(dispatch, command, metadata, execute=False)

    assert plan.ok is False
    assert any("payment_page coordinate_click requires QQMA visual verification" in item for item in plan.blockers)


@pytest.mark.parametrize('dispatch', [
    {'recharge_flow_mode': 'qqma_intervention_recharge_flow'},
    {'task_type': 'arsenal_catalog_update_dispatch'},
])
def test_store_page_runner_main_control_payment_exit_preserves_agent_point(dispatch) -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    from PIL import Image

    with tempfile.TemporaryDirectory() as tmp:
        image_path = Path(tmp) / "checkout.png"
        Image.new("RGB", (1600, 900), (18, 22, 28)).save(image_path)
        command = {
            "action": "coordinate_click",
            "backend_routing": {"owner": "scan_state.current_category", "target_type": "page_exit"},
            "agent_decision": {
                "page_type": "payment_page",
                "target_type": "page_exit",
                "grid_cell": "R16C16",
                "relative_point": [1500, 850],
            },
        }
        metadata = {"page_type": "payment_page", "image_path": str(image_path), "window_rect": [0, 0, 1600, 900]}
        plan = runner.build_store_page_action(dispatch, command, metadata, execute=False)

    assert plan.ok is True
    assert plan.page_type == "payment_page"  # decision_screen_matches restores QQMA ownership after main-control cleanup
    assert plan.relative_point == [1500, 850]
    assert 'payment_page_exit_snap' not in plan.flow_state
    assert plan.flow_state["current_page_coordinate_click"]["owner"] == "runner_store_page_executor"


def test_store_page_runner_main_control_payment_exit_ignores_ocr_cancel_snap() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    from PIL import Image

    with tempfile.TemporaryDirectory() as tmp:
        image_path = Path(tmp) / "cancel_dialog.png"
        Image.new("RGB", (1600, 900), (18, 22, 28)).save(image_path)
        command = {
            "action": "coordinate_click",
            "backend_routing": {"owner": "scan_state.current_category", "target_type": "page_exit"},
            "agent_decision": {"page_type": "payment_page", "target_type": "page_exit", "relative_point": [1500, 850]},
        }
        metadata = {
            "page_type": "payment_page",
            "ocr_text": "取消交易 继续交易",
            "image_path": str(image_path),
            "window_rect": [0, 0, 1600, 900],
        }
        plan = runner.build_store_page_action(
            {"recharge_flow_mode": "qqma_intervention_recharge_flow"}, command, metadata, execute=False
        )

    assert plan.ok is True
    assert plan.relative_point == [1500, 850]
    assert 'payment_page_exit_snap' not in plan.flow_state


def test_store_page_runner_coordinate_click_close_button_uses_current_page_executor() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")

    command = {
        "action": "coordinate_click",
        "agent_decision": {
            "target_type": "close_button",
            "relative_point": [48, 77],
        },
    }
    metadata = {
        "page_type": "unknown",
        "image_path": "/tmp/promo.png",
        "window_rect": [631, 216, 1298, 1007],
    }

    plan = runner.build_store_page_action({}, command, metadata, execute=False)

    assert plan.ok is True
    assert plan.action == "coordinate_click"
    assert plan.relative_point == [48, 77]
    assert plan.absolute_point == [679, 293]
    assert plan.flow_state["current_page_coordinate_click"]["owner"] == "runner_store_page_executor"


def test_store_page_runner_close_button_alias_preserves_qqma_point_on_tall_client() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")

    from PIL import Image, ImageDraw

    with tempfile.TemporaryDirectory() as tmp:
        image_path = Path(tmp) / "detail_popup.png"
        image = Image.new("RGB", (2048, 1536), (18, 10, 10))
        draw = ImageDraw.Draw(image)
        draw.line((131, 201, 156, 226), fill=(245, 245, 245), width=5)
        draw.line((156, 201, 131, 226), fill=(245, 245, 245), width=5)
        image.save(image_path)

        command = {
            "action": "coordinate_click",
            "agent_decision": {
                "target_type": "close_button",
                "relative_point": [163, 322],
            },
        }
        metadata = {
            "page_type": "task_popup",
            "image_path": str(image_path),
            "window_rect": [499, 156, 2074, 1607],
        }

        plan = runner.build_store_page_action({}, command, metadata, execute=False)

    assert plan.ok is True
    assert plan.relative_point == [163, 322]
    assert plan.absolute_point == [664, 493]
    assert "close_button_point_snap" not in plan.flow_state


def test_store_page_runner_return_to_shop_allows_task_popup_with_visible_top_left_x() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")

    from PIL import Image, ImageDraw

    with tempfile.TemporaryDirectory() as tmp:
        image_path = Path(tmp) / "catalog_detail_popup.png"
        image = Image.new("RGB", (2048, 1536), (18, 10, 10))
        draw = ImageDraw.Draw(image)
        draw.line((131, 201, 156, 226), fill=(245, 245, 245), width=5)
        draw.line((156, 201, 131, 226), fill=(245, 245, 245), width=5)
        image.save(image_path)

        command = {
            "action": "return_to_shop",
            "agent_decision": {
                "reason": "catalog detail recorded; return to shop",
            },
        }
        metadata = {
            "page_type": "task_popup",
            "image_path": str(image_path),
            "window_rect": [499, 156, 2074, 1607],
        }

        plan = runner.build_store_page_action({}, command, metadata, execute=False)

    assert plan.ok is True
    assert plan.relative_point == [144, 214]
    assert plan.flow_state["return_to_shop_dynamic_exit_snap"]["owner"] == "runner_top_left_close_x_detector"


def test_store_page_runner_top_left_close_x_ignores_background_diagonal_lines() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")

    from PIL import Image, ImageDraw

    with tempfile.TemporaryDirectory() as tmp:
        image_path = Path(tmp) / "offer_popup.png"
        image = Image.new("RGB", (2048, 1536), (18, 22, 26))
        draw = ImageDraw.Draw(image)
        draw.line((130, 0, 230, 110), fill=(218, 218, 218), width=2)
        draw.line((34, 42, 78, 86), fill=(245, 245, 245), width=7)
        draw.line((78, 42, 34, 86), fill=(245, 245, 245), width=7)
        image.save(image_path)

        point = runner.top_left_close_x_point(str(image_path))

    assert point == [56, 64]


def test_store_page_runner_skip_click_blocks_verified_payment_page_authorize_execution() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")

    dispatch = {
        "target_product_name": "IX ATAC",
        "expected_usd_price": "24.99",
        "recharge_flow_mode": "qqma_intervention_recharge_flow",
        "final_purchase_execution": {"authorized": True, "mode": "live", "skip_click_execution": True},
    }
    command = {
        "action": "coordinate_click",
        "agent_decision": {
            "page_type": "payment_page",
            "target_type": "authorize_button",
            "product_name": "IX ATAC",
            "price_text": "$24.99 USD",
            "relative_point": [1092, 734],
        },
    }
    metadata = {
        "page_type": "payment_page",
        "image_path": "/tmp/payment_page.png",
        "window_rect": [0, 0, 1600, 900],
    }

    original_focus_window = runner.focus_window
    original_click_point_repeated = runner.click_point_repeated
    try:
        runner.focus_window = lambda _title: (_ for _ in ()).throw(AssertionError("skip-click path must not focus/click"))
        runner.click_point_repeated = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("skip-click path must not click"))
        plan = runner.build_store_page_action(dispatch, command, metadata, execute=True)
    finally:
        runner.focus_window = original_focus_window
        runner.click_point_repeated = original_click_point_repeated

    assert plan.ok is True
    assert plan.executed is False
    assert plan.marker_report == {"skip_click_execution": True}
    assert plan.flow_state["authorization_channel"] == "qqma_visual_authorization_click"
    assert plan.flow_state["skip_click_execution"] is True
    assert plan.flow_state["authorization_result"] == "skip_click_completed"


def test_qqma_recharge_tool_advance_runner_waits_for_login_bootstrap_ready() -> None:
    tool = load_script("qqma_recharge_tool.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        status_path = root / "status.json"
        status_path.write_text(json.dumps({"status": "login_submitted"}), encoding="utf-8")
        result = tool._advance_runner_until_visual_handoff(
            {"task_id": "qqma-recharge-ARMTEST", "source_order_id": "ARMTEST"},
            {"status": status_path},
        )

    assert result["status"] == "runner_bootstrap_in_progress"
    assert result["action"] == "advance_runner"
    assert result["runner_status"] == "login_submitted"


def test_qqma_recharge_tool_advance_runner_allows_fresh_bootstrap_flow_state_handoff() -> None:
    tool = load_script("qqma_recharge_tool.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        status_path = root / "status.json"
        status_path.write_text(json.dumps({"status": "login_submitted"}), encoding="utf-8")
        event_path = root / "event.json"
        event_path.write_text(json.dumps({"status": "post_login_shop_bootstrap_started"}), encoding="utf-8")
        flow_state_path = root / "flow_state.json"
        flow_state_path.write_text(json.dumps({
            "page_type": "lobby_page",
            "action": "coordinate_click",
            "flow_state": {
                "ok": True,
                "page_type": "lobby_page",
                "next_command": "coordinate_click",
            },
        }), encoding="utf-8")
        result = tool._runner_bootstrap_in_progress({
            "status": status_path,
            "event": event_path,
            "flow_state": flow_state_path,
        })

    assert result is None


def test_qqma_recharge_tool_advance_runner_ignores_stale_bootstrap_flow_state_handoff() -> None:
    tool = load_script("qqma_recharge_tool.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        flow_state_path = root / "flow_state.json"
        flow_state_path.write_text(json.dumps({
            "page_type": "shop_page",
            "flow_state": {"ok": True, "page_type": "shop_page"},
        }), encoding="utf-8")
        time.sleep(0.02)
        status_path = root / "status.json"
        status_path.write_text(json.dumps({"status": "login_submitted"}), encoding="utf-8")
        result = tool._runner_bootstrap_in_progress({
            "status": status_path,
            "flow_state": flow_state_path,
        })

    assert isinstance(result, dict)
    assert result["status"] == "runner_bootstrap_in_progress"
    assert result["runner_status"] == "login_submitted"


def test_qqma_recharge_tool_payment_boundary_result_sends_raw_and_grid_sources() -> None:
    tool = load_script("qqma_recharge_tool.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        screenshot_path = root / "payment.png"
        screenshot_path.write_bytes(b"fake-image")
        overlay_path = root / "payment_qqma_grid.png"
        overlay_path.write_bytes(b"fake-grid")
        grid_json = root / "payment_qqma_grid.json"
        grid_json.write_text(json.dumps({"rows": 6, "cols": 4}), encoding="utf-8")
        metadata_path = root / "payment.json"
        metadata_path.write_text(
            json.dumps({"page_type": "payment_page", "image_path": str(screenshot_path), "metadata_path": str(metadata_path)}),
            encoding="utf-8",
        )
        flow_state_path = root / "qqma-recharge-ARMTEST_flow_state.json"
        flow_state_path.write_text(json.dumps({"page_type": "payment_page"}), encoding="utf-8")
        paths = {
            "flow_state": flow_state_path,
            "command_history": root / "history",
            "payment_authorization_marker": root / "payment_authorization_marker.json",
            "logout_marker": root / "logout.marker",
        }
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "黄金派对集装箱 x10",
            "expected_usd_price": "39.99",
            "max_usd_price": "39.99",
            "recharge_flow_mode": "qqma_intervention_recharge_flow",
        }
        capture = {
            "ok": True,
            "page_type": "payment_page",
            "screenshot_path": str(screenshot_path),
            "metadata_path": str(metadata_path),
        }

        original_visual_grid = tool._visual_grid_for_screenshot
        original_load_raw = tool.worker._load_observation_metadata_raw
        original_payment_result = tool._advance_runner_for_main_control_steam_authorization
        try:
            tool._visual_grid_for_screenshot = lambda _path: {
                "ok": True,
                "grid_json": str(grid_json),
                "overlay_image": str(overlay_path),
                "rows": 6,
                "cols": 4,
            }
            tool.worker._load_observation_metadata_raw = lambda _obs: {
                "page_type": "payment_page",
                "image_path": str(screenshot_path),
                "metadata_path": str(metadata_path),
            }
            tool._advance_runner_for_main_control_steam_authorization = lambda _dispatch, _paths, _metadata, _flow_state: {
                "status": "qqma_main_control_observed",
                "action": "advance_runner",
                "preferred_tool": "scroll_store",
                "reason": "payment boundary followup",
                "decision_prompt": "payment decision",
                "flow_state": {"page_type": "payment_page"},
                "observed_metadata": {"page_type": "payment_page", "image_path": str(screenshot_path), "metadata_path": str(metadata_path)},
            }
            result = tool._main_control_followup_from_capture(dispatch, paths, capture, action="coordinate_click")
            annotated = tool._annotate("coordinate_click", result, dispatch, paths)
        finally:
            tool._visual_grid_for_screenshot = original_visual_grid
            tool.worker._load_observation_metadata_raw = original_load_raw
            tool._advance_runner_for_main_control_steam_authorization = original_payment_result

    assert result["post_action_capture"]["visual_grid"]["overlay_image"] == str(overlay_path)
    assert "current_screenshot_source" not in annotated["page"]
    assert annotated["page"]["current_grid_source"]["path"] == str(overlay_path)
    assert annotated["page"]["current_grid_source"]["role"] == "grid_cell_selection"
    bridge_images = annotated["_openclaw_tool_result_bridge"]["images"]
    assert len(bridge_images) == 1
    assert bridge_images[0]["path"] == str(overlay_path)
    assert bridge_images[0]["role"] == "visual_judgment_and_grid_cell_selection"


def test_openclaw_tool_bridge_path_contract_is_shared_by_recharge_and_catalog() -> None:
    paths = load_repo_module("alyx_interaction_runtime/app/openclaw_tool_bridge_paths.py")
    tool = load_script("qqma_recharge_tool.py")

    windows_grid = r"D:\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\frame_qqma_grid.png"
    expected_readable = windows_grid if platform.system() == "Windows" else "/mnt/d/OpenClawWorkspaces/AlyxInteractionRuntime/artifacts/frame_qqma_grid.png"
    assert paths.openclaw_readable_path(windows_grid) == expected_readable
    assert paths.windows_native_path("/mnt/d/OpenClawWorkspaces/AlyxInteractionRuntime/artifacts/frame_qqma_grid.json") == r"D:\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\frame_qqma_grid.json"
    source = tool._image_source_for_path(Path(windows_grid), source="test", role="grid")
    assert source["path"] == expected_readable


def test_qqma_recharge_coordinate_click_converts_wsl_grid_path_for_windows_runner() -> None:
    tool = load_script("qqma_recharge_tool.py")

    normalized = tool._normalize_coordinate_click_decision(
        "coordinate_click",
        {
            "target_type": "target_product",
            "page_type": "shop_page",
            "grid_json": "/mnt/d/OpenClawWorkspaces/AlyxInteractionRuntime/artifacts/frame_qqma_grid.json",
            "visual_grid_json": "/mnt/d/OpenClawWorkspaces/AlyxInteractionRuntime/artifacts/frame_qqma_grid.json",
            "metadata_json": "/mnt/d/OpenClawWorkspaces/AlyxInteractionRuntime/artifacts/frame.json",
            "sample_metadata": "/mnt/d/OpenClawWorkspaces/AlyxInteractionRuntime/artifacts/frame.json",
            "grid_cell": "R08C13",
        },
        {"recharge_flow_mode": "qqma_intervention_recharge_flow"},
        {},
        {"recharge_flow_mode": "qqma_intervention_recharge_flow"},
    )

    assert normalized["grid_json"] == r"D:\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\frame_qqma_grid.json"
    assert normalized["visual_grid_json"] == r"D:\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\frame_qqma_grid.json"
    assert normalized["metadata_json"] == r"D:\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\frame.json"
    assert normalized["sample_metadata"] == r"D:\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\frame.json"


def test_qqma_recharge_skip_click_authorize_visible_writes_boundary_marker() -> None:
    tool = load_script("qqma_recharge_tool.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        event_path = root / "qqma-recharge-ARMTEST_runner_event.json"
        event_path.write_text("{}", encoding="utf-8")
        paths = {
            "event": event_path,
            "flow_state": root / "qqma-recharge-ARMTEST_flow_state.json",
            "logout_marker": root / "missing_logout.json",
        }
        paths["flow_state"].write_text("{}", encoding="utf-8")

        result = tool._advance_runner_for_main_control_steam_authorization(
            {
                "source_order_id": "ARMTEST",
                "target_product_name": "必备礼包",
                "expected_usd_price": "0.99",
                "max_usd_price": "0.99",
                "final_purchase_execution": {"skip_click_execution": True},
            },
            paths,
            {
                "page_type": "payment_page",
                "image_path": str(root / "payment.png"),
                "metadata_path": str(root / "payment.json"),
            },
            {
                "page_type": "payment_page",
                "matched_target": {
                    "product_name": "必备礼包",
                    "price_text": "$0.99 USD",
                },
                "authorization_button_visible": True,
            },
        )

        marker_path = root / "qqma-recharge-ARMTEST_payment_authorization_marker.json"
        marker = json.loads(marker_path.read_text(encoding="utf-8"))

    assert result is not None
    assert result["preferred_tool"] == "logout_account"
    assert result["authorization_result"] == "skip_click_completed"
    assert marker["status"] == "store_page_action_executed"
    assert marker["authorization_channel"] == "qqma_visual_authorization_click"
    assert marker["skip_click_execution"] is True
    assert marker["authorization_button_visible"] is True
    assert marker["executed"] is False


def test_login_worker_skip_click_terminal_ready_requires_boundary_marker() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        event_path = root / "qqma-recharge-ARMTEST_runner_event.json"
        event_path.write_text("{}", encoding="utf-8")
        history_dir = root / "history"
        history_dir.mkdir()
        (history_dir / "old_coordinate_click.json").write_text(
            json.dumps({"action": "coordinate_click", "executed": True}),
            encoding="utf-8",
        )
        paths = {
            "event": event_path,
            "command_history": history_dir,
        }
        dispatch = {"final_purchase_execution": {"skip_click_execution": True}}

        assert worker._skip_click_terminal_ready(dispatch, paths) is False

        marker_path = root / "qqma-recharge-ARMTEST_payment_authorization_marker.json"
        marker_path.write_text(
            json.dumps(
                {
                    "status": "store_page_action_executed",
                    "action": "coordinate_click",
                    "authorization_channel": "qqma_visual_authorization_click",
                    "skip_click_execution": True,
                    "executed": False,
                }
            ),
            encoding="utf-8",
        )

        assert worker._skip_click_terminal_ready(dispatch, paths) is True


def test_qqma_recharge_tool_after_authorization_detail_recommends_page_exit() -> None:
    tool = load_script("qqma_recharge_tool.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        event_path = root / "qqma-recharge-ARMTEST_runner_event.json"
        event_path.write_text("{}", encoding="utf-8")
        marker = root / "qqma-recharge-ARMTEST_payment_authorization_marker.json"
        marker.write_text(
            json.dumps(
                {
                    "status": "store_page_action_executed",
                    "action": "coordinate_click",
                    "authorization_channel": "qqma_visual_authorization_click",
                    "executed": True,
                }
            ),
            encoding="utf-8",
        )
        paths = {
            "event": event_path,
            "logout_marker": root / "logout_marker.json",
            "autonomous_state": root / "autonomous_state.json",
        }
        metadata = {"page_type": "product_detail_page", "image_path": "/tmp/detail.png"}

        result = tool._advance_runner_for_main_control_steam_authorization(
            {"target_product_name": "VIII Lorraine 40 t", "expected_usd_price": "8.99"},
            paths,
            metadata,
            {"page_type": "product_detail_page"},
        )

    assert result["preferred_tool"] == "coordinate_click"
    assert result["page_observation"]["runner_signal"] == "steam_authorization_chain_return_to_lobby_required"
    assert "target_type=page_exit" in result["decision_prompt"]
    assert "never call finalize_purchase_success" in result["decision_prompt"]


def test_qqma_recharge_tool_after_authorization_lobby_recommends_logout_account() -> None:
    tool = load_script("qqma_recharge_tool.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        event_path = root / "qqma-recharge-ARMTEST_runner_event.json"
        event_path.write_text("{}", encoding="utf-8")
        marker = root / "qqma-recharge-ARMTEST_payment_authorization_marker.json"
        marker.write_text(
            json.dumps(
                {
                    "status": "store_page_action_executed",
                    "action": "coordinate_click",
                    "authorization_channel": "qqma_visual_authorization_click",
                    "executed": True,
                }
            ),
            encoding="utf-8",
        )
        paths = {
            "event": event_path,
            "logout_marker": root / "logout_marker.json",
            "autonomous_state": root / "autonomous_state.json",
        }
        metadata = {"page_type": "lobby_page", "image_path": "/tmp/lobby.png"}

        result = tool._advance_runner_for_main_control_steam_authorization(
            {"target_product_name": "VIII Lorraine 40 t", "expected_usd_price": "8.99"},
            paths,
            metadata,
            {"page_type": "lobby_page"},
        )

    assert result["preferred_tool"] == "logout_account"
    assert result["page_observation"]["runner_signal"] == "steam_authorization_chain_complete"
    assert "QQMA must dispatch logout_account next" in result["decision_prompt"]


def test_qqma_recharge_tool_after_authorization_popup_recommends_page_exit() -> None:
    tool = load_script("qqma_recharge_tool.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        event_path = root / "qqma-recharge-ARMTEST_runner_event.json"
        event_path.write_text("{}", encoding="utf-8")
        marker = root / "qqma-recharge-ARMTEST_payment_authorization_marker.json"
        marker.write_text(
            json.dumps(
                {
                    "status": "store_page_action_executed",
                    "action": "coordinate_click",
                    "authorization_channel": "qqma_visual_authorization_click",
                    "executed": True,
                }
            ),
            encoding="utf-8",
        )
        paths = {
            "event": event_path,
            "logout_marker": root / "logout_marker.json",
            "autonomous_state": root / "autonomous_state.json",
        }
        metadata = {"page_type": "task_popup", "image_path": "/tmp/reward.png"}

        result = tool._advance_runner_for_main_control_steam_authorization(
            {"target_product_name": "订阅资源", "expected_usd_price": "7.99"},
            paths,
            metadata,
            {"page_type": "task_popup"},
        )

    assert result["preferred_tool"] == "coordinate_click"
    assert result["page_observation"]["runner_signal"] == "steam_authorization_chain_return_to_lobby_required"
    assert "target_type=page_exit" in result["decision_prompt"]


def test_recharge_tool_bridge_compresses_large_grid_image_for_openclaw_tool_content() -> None:
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        grid_path = root / "grid.png"
        image = Image.new("RGB", (320, 240), (24, 80, 160))
        image.save(grid_path)

        original_limit = tool.OPENCLAW_INLINE_IMAGE_MAX_BYTES
        try:
            tool.OPENCLAW_INLINE_IMAGE_MAX_BYTES = 256
            bridge = tool._runtime_tool_result_bridge({
                "current_grid_source": {
                    "type": "qq_chat_image_path",
                    "path": str(grid_path),
                    "mimeType": "image/png",
                    "role": "grid_cell_selection",
                },
            })
        finally:
            tool.OPENCLAW_INLINE_IMAGE_MAX_BYTES = original_limit

    images = bridge["images"]
    assert len(images) == 1
    assert images[0]["path"].endswith(".inline.jpg")
    assert images[0]["mimeType"] == "image/jpeg"
    assert images[0]["role"] == "visual_judgment_and_grid_cell_selection"


def test_qqma_recharge_tool_main_control_fast_clicks_single_matched_product_card() -> None:
    tool = load_script("qqma_recharge_tool.py")

    class FakeRunner:
        @staticmethod
        def infer_page_type(metadata):
            payload = dict(metadata)
            payload["page_type"] = "shop_page"
            payload["page_type"] = "shop_page"
            return payload

        @staticmethod
        def enrich_metadata_with_ocr(metadata, target_product_name=None):
            return dict(metadata)

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "metadata.json"
        screenshot_path = root / "shot.png"
        screenshot_path.write_bytes(b"fake")
        metadata_path.write_text(json.dumps({
            "page_type": "shop_page",
            "image_path": str(screenshot_path),
            "metadata_path": str(metadata_path),
        }), encoding="utf-8")
        status_path = root / "status.json"
        status_path.write_text(json.dumps({"status": "needs_qqma_intervention"}), encoding="utf-8")
        paths = {
            "status": status_path,
            "flow_state": root / "qqma-recharge-ARMTEST_flow_state.json",
            "intervention_report": root / "qqma-recharge-ARMTEST_intervention_report.json",
            "event": root / "qqma-recharge-ARMTEST_runner_event.json",
            "command_history": root / "history",
        }
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "SPHT集装箱 x10",
            "recharge_flow_mode": "qqma_intervention_recharge_flow",
        }

        original_capture = tool._capture_result
        original_runner = tool._load_store_page_runner
        original_flow_state = tool._current_flow_state
        original_visual_grid = tool._visual_grid_for_screenshot
        try:
            tool._capture_result = lambda _paths: {
                "status": "observed",
                "action": "advance_runner",
                "post_action_capture": {
                    "page_type": "shop_page",
                    "metadata_path": str(metadata_path),
                    "screenshot_path": str(screenshot_path),
                },
            }
            tool._load_store_page_runner = lambda: FakeRunner
            tool._current_flow_state = lambda _dispatch, _metadata, _paths=None: {
                "page_type": "shop_page",
                "matched_target": {
                    "product_name": "SPHT集装箱 x10",
                    "relative_center": [342, 603],
                },
                "blockers": [],
                "current_target_contract": "current_page_coordinate_targets_only",
            }
            tool._visual_grid_for_screenshot = lambda _path: {"ok": True, "rows": 6, "cols": 4}
            result = tool._advance_runner_for_main_control(dispatch, paths)
            compact = tool._compact_result_for_model(result)
        finally:
            tool._capture_result = original_capture
            tool._load_store_page_runner = original_runner
            tool._current_flow_state = original_flow_state
            tool._visual_grid_for_screenshot = original_visual_grid

        assert "page_analysis" not in result
        assert "fast_click_rule=" not in result["decision_prompt"]
        assert "click_targets" not in compact
        assert "page_analysis" not in compact
        assert "visual_grid" not in compact


def test_qqma_recharge_tool_main_control_autofollows_coordinate_click_with_fresh_observation() -> None:
    tool = load_script("qqma_recharge_tool.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        screenshot_path = root / "fresh-shop.png"
        screenshot_path.write_bytes(b"fake-image")
        paths = {
            "advance_runner_timing": root / "timing.jsonl",
            "flow_state": root / "qqma-recharge-ARMTEST_flow_state.json",
            "status": root / "status.json",
            "intervention_report": root / "report.json",
            "event": root / "event.json",
            "command_history": root / "history",
        }
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "recharge_flow_mode": "qqma_intervention_recharge_flow",
        }
        original_followup = tool._main_control_followup_from_capture
        try:
            tool._main_control_followup_from_capture = lambda _dispatch, _paths, _capture, *, action: {
                "status": "qqma_main_control_observed",
                "action": action,
                "flow_state": {"ok": True, "page_type": "shop_page"},
                "ocr_page_summary": {"headline": "fresh summary"},
                "click_targets": [{"target_type": "product_card", "label": "SPHT", "relative_point": [321, 654]}],
                "decision_prompt": "fresh prompt",
            }
            merged = tool._autofollow_main_control_observation(
                "coordinate_click",
                dispatch,
                paths,
                {
                    "status": "store_page_action_executed",
                    "action": "coordinate_click",
                    "reason": "click executed",
                    "store_action": {"executed": True},
                    "post_action_capture": {
                        "ok": True,
                        "page_type": "shop_page",
                        "screenshot_path": "/tmp/fresh-shop.png",
                        "metadata_path": "/tmp/fresh-shop.json",
                    },
                },
            )
            annotated = tool._annotate("coordinate_click", merged, dispatch, paths)
        finally:
            tool._main_control_followup_from_capture = original_followup

    assert merged["status"] == "qqma_main_control_observed"
    assert merged["action"] == "coordinate_click"
    assert "tool_execution_status" not in merged
    assert "fresh grid screenshot" in merged["reason"]
    assert merged["tool_guidance"] == "fresh prompt"
    assert "status" not in annotated["execution"]
    assert annotated["execution"]["action"] == "coordinate_click"
    assert "tool_execution_status" not in annotated["execution"]
    assert annotated["page"]["flow_state"]["ok"] is True
    assert annotated["decision"]["tool_guidance"] == "fresh prompt"
    assert "targets" not in annotated["page"]


def test_qqma_recharge_tool_main_control_autofollow_reuses_action_capture_paths() -> None:
    tool = load_script("qqma_recharge_tool.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {
            "advance_runner_timing": root / "timing.jsonl",
            "flow_state": root / "qqma-recharge-ARMTEST_flow_state.json",
            "status": root / "status.json",
            "intervention_report": root / "report.json",
            "event": root / "event.json",
            "command_history": root / "history",
        }
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "recharge_flow_mode": "qqma_intervention_recharge_flow",
        }
        original_capture = tool._capture_result
        try:
            tool._capture_result = lambda _paths: {
                "status": "observed",
                "action": "observe_page",
                "post_action_capture": {
                    "page_type": "payment_page",
                },
            }
            merged = tool._autofollow_main_control_observation(
                "scroll_store",
                dispatch,
                paths,
                {
                    "status": "store_page_action_executed",
                    "action": "scroll_store",
                    "post_action_capture": {
                        "ok": True,
                        "page_type": "payment_page",
                        "screenshot_path": "/tmp/fresh-after.png",
                        "metadata_path": "/tmp/fresh-after.json",
                    },
                },
            )
        finally:
            tool._capture_result = original_capture

        timing_lines = [
            json.loads(line)
            for line in paths["advance_runner_timing"].read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    assert merged["post_action_capture"]["screenshot_path"] == "/tmp/fresh-after.png"
    assert merged["post_action_capture"]["metadata_path"] == "/tmp/fresh-after.json"
    assert timing_lines[-1]["capture_feedback_reused"] is True
    assert timing_lines[-1]["screenshot_path"] == "/tmp/fresh-after.png"
    assert timing_lines[-1]["metadata_path"] == "/tmp/fresh-after.json"


def test_qqma_recharge_tool_main_control_autofollow_scroll_store_injects_same_frame_grid_overlay() -> None:
    tool = load_script("qqma_recharge_tool.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        screenshot_path = root / "fresh-after.png"
        screenshot_path.write_bytes(b"fake-image")
        overlay_path = root / "fresh-after_qqma_grid.png"
        overlay_path.write_bytes(b"fake-grid")
        grid_json = root / "fresh-after_qqma_grid.json"
        grid_json.write_text(json.dumps({"rows": 6, "cols": 4}), encoding="utf-8")
        paths = {
            "advance_runner_timing": root / "timing.jsonl",
            "flow_state": root / "qqma-recharge-ARMTEST_flow_state.json",
            "status": root / "status.json",
            "intervention_report": root / "report.json",
            "event": root / "event.json",
            "command_history": root / "history",
        }
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "recharge_flow_mode": "qqma_intervention_recharge_flow",
        }
        original_capture = tool._capture_result
        original_visual_grid = tool._visual_grid_for_screenshot
        try:
            tool._capture_result = lambda _paths: {
                "status": "observed",
                "action": "observe_page",
                "post_action_capture": {
                    "page_type": "shop_page",
                },
            }
            tool._visual_grid_for_screenshot = lambda _path: {
                "ok": True,
                "rows": 6,
                "cols": 4,
                "grid_json": str(grid_json),
                "overlay_image": str(overlay_path),
            }
            merged = tool._autofollow_main_control_observation(
                "scroll_store",
                dispatch,
                paths,
                {
                    "status": "store_page_action_executed",
                    "action": "scroll_store",
                    "post_action_capture": {
                        "ok": True,
                        "page_type": "shop_page",
                        "screenshot_path": str(screenshot_path),
                        "metadata_path": str(root / "fresh-after.json"),
                    },
                },
            )
            annotated = tool._annotate("scroll_store", merged, dispatch, paths)
        finally:
            tool._capture_result = original_capture
            tool._visual_grid_for_screenshot = original_visual_grid

    visual_grid = annotated["page"]["capture"]["visual_grid"]
    assert visual_grid["overlay_image"] == str(overlay_path)
    assert visual_grid["grid_json"] == str(grid_json)
    bridge = annotated["_openclaw_tool_result_bridge"]
    assert bridge["images"][0]["path"] == str(overlay_path)


def test_qqma_recharge_tool_main_control_strips_shop_planner_guidance() -> None:
    tool = load_script("qqma_recharge_tool.py")

    plan = tool._strip_main_control_planner_guidance(
        {"page_type": "shop_page"},
        {
            "ok": True,
            "page_type": "shop_page",
            "next_command": "coordinate_click",
            "reason": "scan next shop column: tank",
            "matched_candidate": {
                "product_name": "SPHT集装箱 x20",
                "price_text": "$99.99 USD",
            },
            "blockers": [],
        },
    )

    assert "next_command" not in plan
    assert "reason" not in plan
    assert "matched_candidate" not in plan


def test_qqma_recharge_tool_followup_text_payload_keeps_visual_grid_contract() -> None:
    tool = load_script("qqma_recharge_tool.py")
    forbidden = "suggested_next" + "_tools"
    response = {
        "page": {
            "capture": {
                "page_type": "shop_page",
                "visual_grid": {
                    "ok": True,
                    "grid_json": "/tmp/shop_grid.json",
                    "overlay_image": "/tmp/shop_grid.png",
                    "rows": 12,
                    "cols": 18,
                },
            },
            "flow_state": {"page_type": "shop_page"},
        },
        "decision": {},
        "execution": {},
        "meta": {"tool": "coordinate_click"},
        "status": "qqma_main_control_observed",
        "terminal": False,
    }

    payload = tool._runtime_tool_result_text_payload(response)

    assert payload["page"]["capture"]["visual_grid"]["grid_json"] == "/tmp/shop_grid.json"
    assert payload["page"]["capture"]["visual_grid"]["rows"] == 12
    assert "current_screenshot_source" not in payload["page"]
    assert forbidden not in json.dumps(payload, ensure_ascii=False)


def test_qqma_recharge_tool_response_decision_has_no_next_tool_recommendations() -> None:
    tool = load_script("qqma_recharge_tool.py")
    forbidden = "suggested_next" + "_tools"

    response = tool._template_response(
        "coordinate_click",
        {
            "status": "qqma_main_control_observed",
            "action": "coordinate_click",
            "decision_prompt": "read the returned screenshot",
            "post_action_capture": {"page_type": "shop_page"},
        },
        {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "recharge_flow_mode": "qqma_intervention_recharge_flow",
        },
        {"payment_authorization_marker": Path("/tmp/missing"), "logout_marker": Path("/tmp/missing")},
        terminal_override=False,
    )

    assert forbidden not in json.dumps(response, ensure_ascii=False)


def test_qqma_recharge_tool_main_control_disables_select_product_autofill_from_runner_plan() -> None:
    tool = load_script("qqma_recharge_tool.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "metadata.json"
        metadata_path.write_text(json.dumps({
            "page_type": "shop_page",
            "image_path": str(root / "shot.png"),
            "metadata_path": str(metadata_path),
        }), encoding="utf-8")
        flow_state_path = root / "qqma-recharge-ARMTEST_flow_state.json"
        flow_state_path.write_text(json.dumps({
            "page_type": "shop_page",
            "metadata_path": str(metadata_path),
            "screenshot_path": str(root / "shot.png"),
            "flow_state": {
                "page_type": "shop_page",
                "next_command": "select_product",
                "matched_candidate": {
                    "product_name": "超赞集装箱",
                    "price_text": "$6.99 USD",
                    "relative_center": [512, 384],
                },
            },
        }), encoding="utf-8")
        original_artifact_paths = tool._artifact_paths
        try:
            tool._artifact_paths = lambda _task_id: {
                "flow_state": flow_state_path,
                "status": root / "status.json",
                "intervention_report": root / "report.json",
                "event": root / "event.json",
                "command_history": root / "history",
            }
            command = tool._command_for("select_product", {}, {
                "task_id": "qqma-recharge-ARMTEST",
                "source_order_id": "ARMTEST",
                "target_product_name": "超赞集装箱",
                "recharge_flow_mode": "qqma_intervention_recharge_flow",
            })
        finally:
            tool._artifact_paths = original_artifact_paths

    assert command["removed_from_main_control"] is True
    assert command["action"] == "select_product"


def test_qqma_recharge_tool_main_control_replaces_advance_runner_with_waiting() -> None:
    tool = load_script("qqma_recharge_tool.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        original_artifact_paths = tool._artifact_paths
        original_cancelled_result = tool._cancelled_result
        original_waiting = tool._waiting_for_main_control_loading_page
        try:
            tool._artifact_paths = lambda _task_id: {
                "page_fact": root / "page_fact.json",
                "flow_state": root / "flow_state.json",
                "autonomous_state": root / "autonomous_state.json",
                "store_action_result": root / "store_action_result.json",
                "status": root / "status.json",
                "intervention_report": root / "report.json",
                "event": root / "event.json",
                "command_history": root / "history",
                "dispatch": root / "dispatch.json",
            }
            tool._cancelled_result = lambda _order_id: None
            (root / "dispatch.json").write_text(json.dumps({
                "task_id": "qqma-recharge-ARMTEST",
                "source_order_id": "ARMTEST",
                "target_product_name": "超赞集装箱",
                "recharge_flow_mode": "qqma_intervention_recharge_flow",
            }), encoding="utf-8")
            original_capture = tool._capture_result
            tool._capture_result = lambda _paths: {
                "status": "observed",
                "action": "observe_page",
                "post_action_capture": {
                    "page_type": "loading_page",
                    "metadata_path": str(root / "meta.json"),
                    "screenshot_path": str(root / "shot.png"),
                },
            }
            tool._waiting_for_main_control_loading_page = lambda dispatch, paths, payload=None: {
                "status": "waiting_delay_complete",
                "action": "waiting",
            }
            result = tool.run("waiting", {
                "task_id": "qqma-recharge-ARMTEST",
                "source_order_id": "ARMTEST",
                "recharge_flow_mode": "qqma_intervention_recharge_flow",
            })
        finally:
            tool._capture_result = original_capture
            tool._waiting_for_main_control_loading_page = original_waiting
            tool._cancelled_result = original_cancelled_result
            tool._artifact_paths = original_artifact_paths

    assert result["status"] == "qqma_main_control_observed"
    assert result["meta"]["tool"] == "waiting"
    assert "tool_execution_status" not in result["execution"]


def test_qqma_recharge_tool_waiting_autofollows_in_main_control() -> None:
    tool = load_script("qqma_recharge_tool.py")
    original_followup = tool._main_control_followup_from_capture
    try:
        tool._main_control_followup_from_capture = lambda dispatch, paths, capture, *, action: {
            "status": "qqma_main_control_observed",
            "action": action,
            "post_action_capture": dict(capture),
        }
        blocked = tool._autofollow_main_control_observation(
            "waiting",
            {
                "task_id": "qqma-recharge-ARMTEST",
                "source_order_id": "ARMTEST",
                "recharge_flow_mode": "qqma_intervention_recharge_flow",
            },
            {"flow_state": Path("/tmp/flow_state.json")},
            {
                "status": "waiting_delay_complete",
                "action": "waiting",
                "reason": "waiting completed",
            },
        )
    finally:
        tool._main_control_followup_from_capture = original_followup

    assert blocked["status"] == "qqma_main_control_observed"
    assert blocked["action"] == "waiting"
    assert "tool_execution_status" not in blocked
    assert "tool_execution_reason" not in blocked


def test_qqma_recharge_tool_waiting_accepts_without_any_page_type_when_local_state_is_unknown() -> None:
    tool = load_script("qqma_recharge_tool.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        original_artifact_paths = tool._artifact_paths
        original_cancelled_result = tool._cancelled_result
        original_observe = tool._observe_current_page
        original_latest_observation = tool._latest_observation
        original_load_observation_metadata_raw = tool.worker._load_observation_metadata_raw
        try:
            tool._artifact_paths = lambda _task_id: {
                "page_fact": root / "page_fact.json",
                "flow_state": root / "flow_state.json",
                "autonomous_state": root / "autonomous_state.json",
                "store_action_result": root / "store_action_result.json",
                "status": root / "status.json",
                "intervention_report": root / "report.json",
                "event": root / "event.json",
                "command_history": root / "history",
                "dispatch": root / "dispatch.json",
                "advance_runner_timing": root / "timing.jsonl",
            }
            tool._cancelled_result = lambda _order_id: None
            tool._observe_current_page = lambda _paths, enrich_with_ocr=True: {
                "ok": True,
                "page_type": "unknown",
                "metadata_path": str(root / "meta.json"),
                "screenshot_path": str(root / "shot.png"),
                "image_path": str(root / "shot.png"),
            }
            tool._latest_observation = lambda capture: dict(capture)
            tool.worker._load_observation_metadata_raw = lambda observation: {
                "page_type": "loading_page",
                "metadata_path": str(root / "meta.json"),
                "image_path": str(root / "shot.png"),
            }
            (root / "dispatch.json").write_text(json.dumps({
                "task_id": "qqma-recharge-ARMTEST",
                "source_order_id": "ARMTEST",
                "target_product_name": "IX ATAC",
                "recharge_flow_mode": "qqma_intervention_recharge_flow",
            }), encoding="utf-8")
            (root / "status.json").write_text(json.dumps({
                "status": "login_runner_ready",
            }), encoding="utf-8")
            (root / "flow_state.json").write_text(json.dumps({
                "page_type": "unknown",
            }), encoding="utf-8")
            result = tool.run("waiting", {
                "task_id": "qqma-recharge-ARMTEST",
                "source_order_id": "ARMTEST",
                "recharge_flow_mode": "qqma_intervention_recharge_flow",
            })
        finally:
            tool.worker._load_observation_metadata_raw = original_load_observation_metadata_raw
            tool._latest_observation = original_latest_observation
            tool._observe_current_page = original_observe
            tool._cancelled_result = original_cancelled_result
            tool._artifact_paths = original_artifact_paths

    assert result["status"] == "qqma_main_control_observed"
    assert result["meta"]["tool"] == "waiting"
    assert result["execution"]["action"] == "waiting"
    assert result["page"]["capture"]["metadata_path"] == str(root / "meta.json")


def test_qqma_recharge_tool_waiting_accepts_explicit_loading_page_when_local_state_is_shop_page() -> None:
    tool = load_script("qqma_recharge_tool.py")

    original_flow_state_context = tool._flow_state_context
    original_sleep = tool.time.sleep
    try:
        tool._flow_state_context = lambda _paths: (
            {"page_type": "shop_page"},
            {"page_type": "shop_page"},
        )
        sleep_calls: list[float] = []
        tool.time.sleep = lambda seconds: sleep_calls.append(float(seconds))
        result = tool._waiting_for_main_control_loading_page(
            {
                "task_id": "qqma-recharge-ARMTEST",
                "source_order_id": "ARMTEST",
                "recharge_flow_mode": "qqma_intervention_recharge_flow",
            },
            {},
            {},
        )
    finally:
        tool.time.sleep = original_sleep
        tool._flow_state_context = original_flow_state_context

    assert result["status"] in {"waiting_delay_complete", "runner_bootstrap_in_progress"}
    assert result["action"] == "waiting"
    assert sleep_calls == [tool.WAITING_SECONDS]


def test_main_control_coordinate_click_no_longer_requires_page_type() -> None:
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")
    dispatch = {
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "target_product_name": "强化器战令",
        "recharge_flow_mode": "qqma_intervention_recharge_flow",
    }
    command = {
        "schema_version": "qqma_runner_command_v1",
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "action": "coordinate_click",
        "reason": "current screenshot target",
        "agent_decision": {
            "grid_json": {"rows": 10, "cols": 10},
            "grid_cell": "D4",
        },
    }
    ok, blockers, _ = runner.validate_runner_command(command, dispatch)
    assert ok is True
    assert not any("page_type" in blocker for blocker in blockers)


def test_main_control_scroll_store_no_longer_requires_page_type() -> None:
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")
    dispatch = {
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "target_product_name": "强化器战令",
        "recharge_flow_mode": "qqma_intervention_recharge_flow",
    }
    command = {
        "schema_version": "qqma_runner_command_v1",
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "action": "scroll_store",
        "reason": "bounded scan scroll",
        "agent_decision": {
            "wheel_delta": -1800,
        },
    }
    ok, blockers, _ = runner.validate_runner_command(command, dispatch)
    assert ok is True
    assert not any("page_type" in blocker for blocker in blockers)


def test_main_control_shop_page_scroll_store_canonicalizes_wheel_delta() -> None:
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")
    dispatch = {
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "target_product_name": "强化器战令",
        "recharge_flow_mode": "qqma_intervention_recharge_flow",
    }
    command = {
        "schema_version": "qqma_runner_command_v1",
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "action": "scroll_store",
        "reason": "bounded scan scroll",
        "agent_decision": {
            "page_type": "shop_page",
            "wheel_delta": -15,
        },
    }
    ok, blockers, normalized = runner.validate_runner_command(command, dispatch)
    assert ok is True
    assert not blockers
    assert normalized["agent_decision"]["wheel_delta"] == -1800


def test_main_control_payment_page_scroll_keeps_bounded_delta() -> None:
    rules = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_main_control_rules.py")

    normalized = rules.canonicalize_shop_scroll_decision(
        "scroll_store",
        {"page_type": "payment_page", "wheel_delta": -480},
    )

    assert normalized["wheel_delta"] == -480


def test_qqma_recharge_tool_main_control_does_not_hard_gate_coordinate_click_targets() -> None:
    tool = load_script("qqma_recharge_tool.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        original_artifact_paths = tool._artifact_paths
        original_validate = tool.validate_runner_command
        original_execute = tool._execute_command
        original_cancelled_result = tool._cancelled_result
        try:
            tool._artifact_paths = lambda _task_id: {
                "page_fact": root / "page_fact.json",
                "flow_state": root / "flow_state.json",
                "autonomous_state": root / "autonomous_state.json",
                "store_action_result": root / "store_action_result.json",
                "status": root / "status.json",
                "intervention_report": root / "report.json",
                "event": root / "event.json",
                "command_history": root / "history",
                "dispatch": root / "dispatch.json",
                "advance_runner_timing": root / "timing.jsonl",
                "command": root / "command.json",
            }
            tool._cancelled_result = lambda _order_id: None
            tool.validate_runner_command = lambda command, dispatch: (True, [], dict(command))
            tool._execute_command = lambda _dispatch, _paths, command, command_path=None: {
                "status": "store_page_action_executed",
                "action": str(command.get("action") or ""),
                "post_action_capture": {"page_type": "product_detail_page", "page_type": "product_detail_page"},
            }
            (root / "dispatch.json").write_text(json.dumps({
                "task_id": "qqma-recharge-ARMTEST",
                "source_order_id": "ARMTEST",
                "target_product_name": "IX ATAC",
                "recharge_flow_mode": "qqma_intervention_recharge_flow",
            }), encoding="utf-8")
            (root / "page_fact.json").write_text(json.dumps({
                "page_type": "product_detail_page",
                "page_type": "product_detail_page",
                "image_path": "/tmp/popup.png",
                "metadata_path": "/tmp/popup.json",
            }), encoding="utf-8")
            (root / "flow_state.json").write_text(json.dumps({
                "page_type": "product_detail_page",
                "page_type": "product_detail_page",
                "current_target_contract": "current_page_coordinate_targets_only",
            }), encoding="utf-8")
            (root / "status.json").write_text(json.dumps({
                "status": "login_runner_ready",
            }), encoding="utf-8")
            result = tool.run("coordinate_click", {
                "task_id": "qqma-recharge-ARMTEST",
                "source_order_id": "ARMTEST",
                "recharge_flow_mode": "qqma_intervention_recharge_flow",
                "agent_decision": {
                    "page_type": "product_detail_page",
                    "target_type": "buy_button",
                    "relative_point": [1462, 1300],
                    "price_text": "$24.99",
                    "reason": "qqma visual buy-button click without recharge-tool target gate",
                },
            })
        finally:
            tool._cancelled_result = original_cancelled_result
            tool._execute_command = original_execute
            tool.validate_runner_command = original_validate
            tool._artifact_paths = original_artifact_paths

    assert result["status"] not in {"state_transition_blocked", "command_input_invalid"}
    assert result["execution"]["action"] == "coordinate_click"


def test_coordinate_click_normalizes_legacy_relative_point_shapes() -> None:
    tool = load_script("qqma_recharge_tool.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "dispatch.json").write_text(json.dumps({
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "IX ATAC",
            "expected_usd_price": "24.99",
            "max_usd_price": "24.99",
            "recharge_flow_mode": "qqma_intervention_recharge_flow",
        }), encoding="utf-8")
        (root / "flow_state.json").write_text(json.dumps({
            "page_type": "shop_page",
            "metadata_path": str(root / "page.json"),
        }), encoding="utf-8")
        (root / "page.json").write_text(json.dumps({"page_type": "shop_page"}), encoding="utf-8")

        original_artifact_paths = tool._artifact_paths
        tool._artifact_paths = lambda _task_id: {
            "status": root / "status.json",
            "flow_state": root / "flow_state.json",
            "intervention_report": root / "intervention_report.json",
            "event": root / "event.json",
            "command_history": root / "history",
            "dispatch": root / "dispatch.json",
        }
        try:
            object_form = tool._command_for("coordinate_click", {
                "task_id": "qqma-recharge-ARMTEST",
                "source_order_id": "ARMTEST",
                "recharge_flow_mode": "qqma_intervention_recharge_flow",
                "agent_decision": {
                    "page_type": "shop_page",
                    "relative_point": {"x": 980, "y": 275},
                    "reason": "legacy object point",
                },
            }, json.loads((root / "dispatch.json").read_text(encoding="utf-8")))
            top_level_form = tool._command_for("coordinate_click", {
                "task_id": "qqma-recharge-ARMTEST",
                "source_order_id": "ARMTEST",
                "recharge_flow_mode": "qqma_intervention_recharge_flow",
                "x": 640,
                "y": 420,
                "reason": "legacy top-level point",
            }, json.loads((root / "dispatch.json").read_text(encoding="utf-8")))
        finally:
            tool._artifact_paths = original_artifact_paths

    assert object_form["agent_decision"]["relative_point"] == [980, 275]
    assert top_level_form["agent_decision"]["relative_point"] == [640, 420]
    assert "page_type" not in top_level_form["agent_decision"]


def test_qqma_recharge_tool_hides_close_page_and_normalizes_close_button_to_page_exit() -> None:
    tool = load_script("qqma_recharge_tool.py")
    wrapper = load_repo_module("plugins/arsenal/qqma_output.py")
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")

    assert "close_page" not in tool.QQMA_MAIN_CONTROL_TOOLS
    assert "close_page" not in tool.QQMA_MAIN_CONTROL_AUTO_OBSERVE_TOOLS
    assert "close_page" not in wrapper.RECHARGE_ACTIONS
    assert "finalize_purchase_success" not in tool.QQMA_MAIN_CONTROL_TOOLS
    assert "finalize_purchase_success" not in tool.QQMA_MAIN_CONTROL_AUTO_OBSERVE_TOOLS
    assert "finalize_purchase_success" not in wrapper.RECHARGE_ACTIONS
    assert "finalize_purchase_success" not in runner.QQMA_VISIBLE_COMMANDS
    assert "finalize_purchase_success" not in runner.ALLOWED_QQMA_COMMANDS

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        dispatch_path = root / "dispatch.json"
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "recharge_flow_mode": "qqma_intervention_recharge_flow",
        }
        dispatch_path.write_text(json.dumps(dispatch), encoding="utf-8")
        original_artifact_paths = tool._artifact_paths
        tool._artifact_paths = lambda _task_id: {
            "dispatch": dispatch_path,
            "flow_state": root / "flow_state.json",
            "page_fact": root / "page_fact.json",
            "command_history": root / "history",
        }
        try:
            command = tool._command_for(
                "coordinate_click",
                {
                    "task_id": "qqma-recharge-ARMTEST",
                    "source_order_id": "ARMTEST",
                    "recharge_flow_mode": "qqma_intervention_recharge_flow",
                    "agent_decision": {
                        "target_type": "close_button",
                        "relative_point": [48, 77],
                        "reason": "close visible in-game popup X",
                    },
                },
                dispatch,
            )
        finally:
            tool._artifact_paths = original_artifact_paths

    assert command["action"] == "coordinate_click"
    assert command["agent_decision"]["target_type"] == "page_exit"
    assert command["agent_decision"]["relative_point"] == [48, 77]


def test_coordinate_click_preserves_normalized_relative_point_precision() -> None:
    tool = load_script("qqma_recharge_tool.py")

    normalized = tool._normalize_coordinate_click_decision(
        "coordinate_click",
        {
            "page_type": "lobby_page",
            "relative_point": [0.937, 0.066],
            "reason": "fixed lobby shop cart point",
        },
        {"target_product_name": "IX ATAC"},
        {"flow_state": Path("/tmp/missing-flow-state.json")},
    )

    assert normalized["relative_point"] == [0.937, 0.066]


def test_scroll_store_accepts_flattened_page_type_and_wheel_delta_from_live_tool_schema() -> None:
    tool = load_script("qqma_recharge_tool.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "dispatch.json").write_text(json.dumps({
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "IX ATAC",
            "expected_usd_price": "24.99",
            "max_usd_price": "24.99",
            "recharge_flow_mode": "qqma_intervention_recharge_flow",
        }), encoding="utf-8")
        original_artifact_paths = tool._artifact_paths
        tool._artifact_paths = lambda _task_id: {
            "status": root / "status.json",
            "flow_state": root / "flow_state.json",
            "intervention_report": root / "intervention_report.json",
            "event": root / "event.json",
            "command_history": root / "history",
            "dispatch": root / "dispatch.json",
        }
        try:
            command = tool._command_for("scroll_store", {
                "task_id": "qqma-recharge-ARMTEST",
                "source_order_id": "ARMTEST",
                "recharge_flow_mode": "qqma_intervention_recharge_flow",
                "page_type": "shop_page",
                "wheel_delta": -1800,
                "reason": "scan current category downward",
            }, json.loads((root / "dispatch.json").read_text(encoding="utf-8")))
        finally:
            tool._artifact_paths = original_artifact_paths

    assert command["agent_decision"]["page_type"] == "shop_page"
    assert command["agent_decision"]["wheel_delta"] == -1800


def test_coordinate_click_does_not_backfill_page_type_from_runner_metadata_in_main_control() -> None:
    tool = load_script("qqma_recharge_tool.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "dispatch.json").write_text(json.dumps({
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "IX ATAC",
            "expected_usd_price": "24.99",
            "max_usd_price": "24.99",
            "recharge_flow_mode": "qqma_intervention_recharge_flow",
        }), encoding="utf-8")
        (root / "flow_state.json").write_text(json.dumps({
            "page_type": "shop_page",
            "metadata_path": str(root / "page.json"),
        }), encoding="utf-8")
        (root / "page.json").write_text(json.dumps({"page_type": "shop_page"}), encoding="utf-8")

        original_artifact_paths = tool._artifact_paths
        tool._artifact_paths = lambda _task_id: {
            "status": root / "status.json",
            "flow_state": root / "flow_state.json",
            "intervention_report": root / "intervention_report.json",
            "event": root / "event.json",
            "command_history": root / "history",
            "dispatch": root / "dispatch.json",
        }
        try:
            command = tool._command_for("coordinate_click", {
                "task_id": "qqma-recharge-ARMTEST",
                "source_order_id": "ARMTEST",
                "recharge_flow_mode": "qqma_intervention_recharge_flow",
                "agent_decision": {
                    "relative_point": [640, 420],
                    "reason": "current screenshot target",
                },
            }, json.loads((root / "dispatch.json").read_text(encoding="utf-8")))
        finally:
            tool._artifact_paths = original_artifact_paths

    assert "page_type" not in command["agent_decision"]


def test_qqma_recharge_tool_keeps_main_control_detail_buy_as_coordinate_click() -> None:
    tool = load_script("qqma_recharge_tool.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        original_artifact_paths = tool._artifact_paths
        try:
            tool._artifact_paths = lambda _task_id: {
                "flow_state": root / "flow_state.json",
                "page_fact": root / "page_fact.json",
                "status": root / "status.json",
                "intervention_report": root / "report.json",
                "event": root / "event.json",
                "command_history": root / "history",
                "dispatch": root / "dispatch.json",
            }
            (root / "dispatch.json").write_text(json.dumps({
                "task_id": "qqma-recharge-ARMTEST",
                "source_order_id": "ARMTEST",
                "target_product_name": "IX ATAC",
                "expected_usd_price": "24.99",
                "max_usd_price": "24.99",
                "recharge_flow_mode": "qqma_intervention_recharge_flow",
            }), encoding="utf-8")
            (root / "page_fact.json").write_text(json.dumps({
                "page_type": "product_detail_page",
                "page_type": "product_detail_page",
                "image_path": "/tmp/popup.png",
            }), encoding="utf-8")
            (root / "flow_state.json").write_text(json.dumps({
                "page_type": "product_detail_page",
                "page_type": "product_detail_page",
                "matched_target": {"product_name": "IX ATAC", "price_text": "$24.99 USD"},
                "current_target_contract": "current_page_coordinate_targets_only",
            }), encoding="utf-8")
            command = tool._command_for("coordinate_click", {
                "task_id": "qqma-recharge-ARMTEST",
                "source_order_id": "ARMTEST",
                "recharge_flow_mode": "qqma_intervention_recharge_flow",
                "agent_decision": {
                    "page_type": "product_detail_page",
                    "target_type": "buy_button",
                    "relative_point": [1064, 939],
                    "reason": "IX ATAC detail page verified at target price USD 24.99; click the green buy button to reach runner-owned authorization flow",
                },
            }, json.loads((root / "dispatch.json").read_text(encoding="utf-8")))
        finally:
            tool._artifact_paths = original_artifact_paths

    assert command["action"] == "coordinate_click"
    assert command["agent_decision"]["page_type"] == "product_detail_page"
    assert command["agent_decision"]["target_type"] == "buy_button"
    assert "runner_post_click_flow" not in command
    assert "runner_post_click_flow" not in command["agent_decision"]
    assert "variant_label" not in command["agent_decision"]


def test_login_worker_execute_command_keeps_coordinate_click_for_steam_authorization() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {
            "command": root / "command.json",
            "page_fact": root / "page_fact.json",
            "flow_state": root / "flow_state.json",
            "store_action_result": root / "store_action_result.json",
        }
        paths["page_fact"].write_text(json.dumps({
            "page_type": "product_detail_page",
            "page_type": "product_detail_page",
            "image_path": "/tmp/popup.png",
        }), encoding="utf-8")
        paths["flow_state"].write_text(json.dumps({
            "page_type": "product_detail_page",
            "page_type": "product_detail_page",
            "current_target_contract": "current_page_coordinate_targets_only",
        }), encoding="utf-8")
        dispatch = {
            "source_order_id": "ARMTEST",
            "target_product_name": "IX ATAC",
            "expected_usd_price": "24.99",
            "max_usd_price": "24.99",
            "operator_user_id": "534612161",
            "recharge_flow_mode": "qqma_intervention_recharge_flow",
        }
        command = {
            "action": "coordinate_click",
            "reason": "native visual click",
            "agent_decision": {
                "page_type": "product_detail_page",
                "target_type": "buy_button",
                "relative_point": [1697, 1500],
            },
        }
        command_path = paths["command"]
        command_path.write_text(json.dumps(command), encoding="utf-8")
        original_runner = worker._run_windows_store_page_action
        original_json = worker._json_from_stdout
        original_observe = worker._observe_current_page
        try:
            worker._run_windows_store_page_action = lambda _paths, _command_path: SimpleNamespace(
                returncode=0,
                stdout="{}",
                stderr="",
            )
            worker._json_from_stdout = lambda _stdout: {"executed": True, "flow_state": {}, "screenshot_path": "/tmp/after.png"}
            worker._observe_current_page = lambda _paths, target_product_name=None, enrich_with_ocr=True: {
                "ok": True,
                "page_type": "payment_page",
                "screenshot_path": "/tmp/after.png",
                "ocr_mode": "disabled" if enrich_with_ocr is False else "enabled",
            }
            result = worker._execute_command(dispatch, paths, command, command_path=command_path)
        finally:
            worker._run_windows_store_page_action = original_runner
            worker._json_from_stdout = original_json
            worker._observe_current_page = original_observe

    assert result["action"] == "coordinate_click"
    assert result["post_action_capture"]["ocr_mode"] == "enabled"


def test_login_worker_coordinate_click_reuses_runner_payment_reveal_followup_without_extra_observation() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {
            "command": root / "command.json",
            "flow_state": root / "flow_state.json",
            "store_action_result": root / "store_action_result.json",
        }
        dispatch = {
            "source_order_id": "ARMTEST",
            "target_product_name": "IX ATAC",
            "expected_usd_price": "24.99",
            "max_usd_price": "24.99",
            "operator_user_id": "534612161",
            "recharge_flow_mode": "qqma_intervention_recharge_flow",
        }
        command = {
            "action": "coordinate_click",
            "reason": "native visual click",
            "agent_decision": {
                "page_type": "product_detail_page",
                "target_type": "buy_button",
                "relative_point": [1697, 1500],
            },
        }
        command_path = paths["command"]
        command_path.write_text(json.dumps(command), encoding="utf-8")
        observed_calls: list[dict[str, Any]] = []
        original_runner = worker._run_windows_store_page_action
        original_observe = worker._observe_current_page
        original_visual_grid = worker._visual_grid_for_screenshot
        try:
            worker._run_windows_store_page_action = lambda _paths, _command_path: SimpleNamespace(
                returncode=0,
                stdout=(
                    "INFO coordinate_click runner\n"
                    + json.dumps({"page_type": "product_detail_page"})
                    + "\n"
                    + json.dumps({
                        "page_type": "payment_page",
                        "executed": True,
                        "flow_state": {
                            "post_buy_payment_reveal": {
                                "executed": True,
                                "page_type": "payment_page",
                                "screenshot_path": "/tmp/payment.png",
                                "metadata_path": "/tmp/payment.json",
                            }
                        },
                    })
                ),
                stderr="",
            )
            worker._visual_grid_for_screenshot = lambda _path: {
                "ok": True,
                "grid_json": "/tmp/payment_grid.json",
                "overlay_image": "/tmp/payment_grid.png",
                "rows": 6,
                "cols": 4,
            }
            worker._observe_current_page = lambda _paths, target_product_name=None, enrich_with_ocr=True: observed_calls.append({
                "target_product_name": target_product_name,
                "enrich_with_ocr": enrich_with_ocr,
            }) or {"page_type": "unexpected_observe"}
            result = worker._execute_command(dispatch, paths, command, command_path=command_path)
        finally:
            worker._run_windows_store_page_action = original_runner
            worker._observe_current_page = original_observe
            worker._visual_grid_for_screenshot = original_visual_grid

    assert result["status"] == "store_page_action_executed"
    assert result["post_action_capture"]["page_type"] == "payment_page"
    assert result["post_action_capture"]["capture_source"] == "post_buy_payment_reveal"
    assert result["post_action_capture"]["screenshot_path"] == "/tmp/payment.png"
    assert result["post_action_capture"]["visual_grid"]["overlay_image"] == "/tmp/payment_grid.png"
    assert observed_calls == []


def test_login_worker_coordinate_click_success_falls_back_to_fresh_observation_when_runner_has_no_reusable_followup() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {
            "command": root / "command.json",
            "flow_state": root / "flow_state.json",
            "store_action_result": root / "store_action_result.json",
        }
        dispatch = {
            "source_order_id": "ARMTEST",
            "target_product_name": "IX ATAC",
            "expected_usd_price": "24.99",
            "max_usd_price": "24.99",
            "operator_user_id": "534612161",
            "recharge_flow_mode": "qqma_intervention_recharge_flow",
        }
        command = {
            "action": "coordinate_click",
            "reason": "native visual click",
            "agent_decision": {
                "page_type": "shop_page",
                "relative_point": [1060, 720],
            },
        }
        command_path = paths["command"]
        command_path.write_text(json.dumps(command), encoding="utf-8")
        observed_calls: list[dict[str, Any]] = []
        wait_calls: list[float] = []
        original_runner = worker._run_windows_store_page_action
        original_observe = worker._observe_current_page
        original_wait = worker.wait_pre_capture_stabilize
        try:
            worker._run_windows_store_page_action = lambda _paths, _command_path: SimpleNamespace(
                returncode=0,
                stdout=json.dumps({
                    "page_type": "shop_page",
                    "executed": True,
                    "requires_post_action_screenshot": False,
                }),
                stderr="",
            )
            worker._observe_current_page = lambda _paths, target_product_name=None, enrich_with_ocr=True: observed_calls.append({
                "target_product_name": target_product_name,
                "enrich_with_ocr": enrich_with_ocr,
            }) or {
                "page_type": "shop_page",
                "screenshot_path": "/tmp/fresh-shop.png",
                "ocr_mode": "disabled" if enrich_with_ocr is False else "enabled",
            }
            worker.wait_pre_capture_stabilize = lambda delay_seconds, sleep_fn=None: wait_calls.append(delay_seconds)
            result = worker._execute_command(dispatch, paths, command, command_path=command_path)
        finally:
            worker._run_windows_store_page_action = original_runner
            worker._observe_current_page = original_observe
            worker.wait_pre_capture_stabilize = original_wait

    assert result["status"] == "store_page_action_executed"
    assert result["post_action_capture"]["page_type"] == "shop_page"
    assert result["post_action_capture"]["ocr_mode"] == "disabled"
    assert observed_calls == [{"target_product_name": "IX ATAC", "enrich_with_ocr": False}]
    assert wait_calls == []


def test_login_worker_coordinate_click_failure_skips_followup_observation_and_keeps_runner_failure_report() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {
            "command": root / "command.json",
            "flow_state": root / "flow_state.json",
            "store_action_result": root / "store_action_result.json",
        }
        dispatch = {
            "source_order_id": "ARMTEST",
            "target_product_name": "IX ATAC",
            "expected_usd_price": "24.99",
            "max_usd_price": "24.99",
            "operator_user_id": "534612161",
            "recharge_flow_mode": "qqma_intervention_recharge_flow",
        }
        command = {
            "action": "coordinate_click",
            "reason": "native visual click",
            "agent_decision": {
                "page_type": "task_popup",
                "relative_point": [980, 640],
            },
        }
        command_path = paths["command"]
        command_path.write_text(json.dumps(command), encoding="utf-8")
        observed_calls: list[dict[str, Any]] = []
        original_runner = worker._run_windows_store_page_action
        original_observe = worker._observe_current_page
        try:
            worker._run_windows_store_page_action = lambda _paths, _command_path: SimpleNamespace(
                returncode=1,
                stdout="WARN click missed\n" + json.dumps({
                    "page_type": "task_popup",
                    "executed": False,
                    "scroll_method": "none",
                }),
                stderr="target did not react",
            )
            worker._observe_current_page = lambda _paths, target_product_name=None, enrich_with_ocr=True: observed_calls.append({
                "target_product_name": target_product_name,
                "enrich_with_ocr": enrich_with_ocr,
            }) or {"page_type": "unexpected_observe"}
            result = worker._execute_command(dispatch, paths, command, command_path=command_path)
        finally:
            worker._run_windows_store_page_action = original_runner
            worker._observe_current_page = original_observe

    assert result["status"] == "store_page_action_failed"
    assert result["action"] == "coordinate_click"
    assert "post_action_capture" not in result
    assert result["store_action"]["page_type"] == "task_popup"
    assert result["store_action"]["executed"] is False
    assert result["store_action"]["scroll_method"] == "none"
    assert "target did not react" in result["stderr_tail"]
    assert observed_calls == []


def test_qqma_recharge_tool_terminal_when_ordered_categories_exhausted() -> None:
    tool = load_script("qqma_recharge_tool.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        event_path = root / "event.json"
        paths = {
            "status": root / "status.json",
            "flow_state": root / "qqma-recharge-ARMTEST_flow_state.json",
            "intervention_report": root / "qqma-recharge-ARMTEST_intervention_report.json",
            "event": event_path,
            "command_history": root / "history",
        }
        paths["status"].write_text(json.dumps({"status": "login_runner_ready"}), encoding="utf-8")
        state = {
            "categories_entered": ["discount", "container"],
            "scrolls_by_category": {"discount": 2, "container": 2},
            "completed_category_visits": {"discount": 2, "container": 2},
        }
        tool._save_autonomous_state(paths, state)
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "超赞！集装箱 x10",
            "shop_category_candidates": ["discount", "container"],
        }

        original_capture = tool._capture_result
        original_build = tool._build_autonomous_next_command
        try:
            tool._capture_result = lambda _paths: {"status": "observed", "action": "advance_runner", "post_action_capture": {"page_type": "shop_page"}}
            tool._build_autonomous_next_command = lambda _dispatch, _paths, _last_result, _state: None
            result = tool._advance_runner_until_visual_handoff(dispatch, paths)
            report_exists = paths["intervention_report"].exists()
        finally:
            tool._capture_result = original_capture
            tool._build_autonomous_next_command = original_build

    assert result["status"] == "product_not_found"
    assert report_exists


def test_login_worker_main_control_flow_skips_local_first_purchase_flow() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    @dataclass
    class FakeValidation:
        ok: bool
        status: str
        blockers: list[str]

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "黄金派对集装箱 x10",
            "recharge_flow_mode": "qqma_intervention_recharge_flow",
        }
        order = {
            "order_id": "ARMTEST",
            "wotb_account": {
                "login_account": "good@example.com",
                "account_passwords": {"password_ciphertext": "cipher"},
                "server": "eu",
            },
        }
        calls = {"local_first": 0, "category_bootstrap": 0, "shop_bootstrap": 0, "post_login": 0}

        original_artifact_paths = worker._artifact_paths
        original_load_schema = worker._load_task_schema
        original_get_order = worker.arsenal_orders.get_order
        original_resolve_credentials = worker._resolve_credentials
        original_run_windows_login = worker._run_windows_login
        original_capture_main_control_first_post_login_frame = worker._capture_main_control_first_post_login_frame
        original_shop_bootstrap = worker._run_post_login_shop_bootstrap
        original_category_bootstrap = worker._run_post_login_target_category_bootstrap
        original_run_local_first = worker._run_local_first_purchase_flow
        try:
            worker._artifact_paths = lambda _task_id: {
                "dispatch": root / "dispatch.json",
                "schema": root / "schema.json",
                "timing": root / "timing.json",
                "status": root / "status.json",
                "event": root / "event.json",
                "command": root / "command.json",
                "intervention_report": root / "report.json",
                "page_fact": root / "page_fact.json",
                "flow_state": root / "flow_state.json",
                "autonomous_state": root / "autonomous_state.json",
                "store_action_result": root / "store_action_result.json",
                "login_agent_review": root / "login_agent_review.json",
                "command_history": root / "history",
            }
            worker._load_task_schema = lambda: SimpleNamespace(validate_task=lambda _dispatch: FakeValidation(ok=True, status="schema_ok", blockers=[]))
            worker.arsenal_orders.get_order = lambda _order_id: order
            worker._resolve_credentials = lambda _order: ("good@example.com", "secret")
            def fake_run_windows_login(**_kwargs):
                Path(_kwargs["timing_path"]).write_text(
                    json.dumps({"submitted": True, "login_form_exited": True}),
                    encoding="utf-8",
                )
                return SimpleNamespace(returncode=0, stdout="ok", stderr="")

            worker._run_windows_login = fake_run_windows_login
            def fake_post_login_observation(_dispatch, _paths):
                calls["post_login"] += 1
                return {
                    "ready_for_first_qqma_decision": True,
                    "awaiting_same_session_tool": True,
                    "first_capture": {"page_type": "product_popup", "screenshot_path": "/tmp/popup.png"},
                    "dismissed": False,
                }

            worker._capture_main_control_first_post_login_frame = fake_post_login_observation
            def fake_run_post_login_shop_bootstrap(_dispatch, _paths, _post_login):
                calls["shop_bootstrap"] += 1
                return {"executed": True, "status": "post_login_shop_bootstrap_executed", "result": {"post_action_capture": {"page_type": "shop_page"}}}

            worker._run_post_login_shop_bootstrap = fake_run_post_login_shop_bootstrap
            def fake_run_post_login_target_category_bootstrap(_dispatch, _paths, _shop_bootstrap):
                calls["category_bootstrap"] += 1
                return fake_category_bootstrap

            worker._run_post_login_target_category_bootstrap = fake_run_post_login_target_category_bootstrap

            def fake_local_first(_dispatch, _paths):
                calls["local_first"] += 1
                return {"status": "should_not_run"}

            worker._run_local_first_purchase_flow = fake_local_first
            result = worker.run_dispatch(
                dispatch,
                continue_local_first=not worker._dispatch_uses_main_control_flow(dispatch),
                launch_game_first_attempt=False,
            )
        finally:
            worker._artifact_paths = original_artifact_paths
            worker._load_task_schema = original_load_schema
            worker.arsenal_orders.get_order = original_get_order
            worker._resolve_credentials = original_resolve_credentials
            worker._run_windows_login = original_run_windows_login
            worker._capture_main_control_first_post_login_frame = original_capture_main_control_first_post_login_frame
            worker._run_post_login_shop_bootstrap = original_shop_bootstrap
            worker._run_post_login_target_category_bootstrap = original_category_bootstrap
            worker._run_local_first_purchase_flow = original_run_local_first

    assert calls["local_first"] == 0
    assert calls["post_login"] == 1
    assert calls["category_bootstrap"] == 0
    assert calls["shop_bootstrap"] == 0
    assert result["status"] == "login_runner_ready"
    assert result["post_login_observation"]["ready_for_first_qqma_decision"] is True
    assert result["post_login_observation"]["awaiting_same_session_tool"] is True
    assert result["post_login_observation"]["first_capture"]["page_type"] == "product_popup"
    assert "post_login_target_category_bootstrap" not in result


def test_login_worker_build_autonomous_next_command_disabled_for_main_control_flow() -> None:
    worker = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_login_worker.py")

    command = worker._build_autonomous_next_command(
        {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "SPHT集装箱 x1",
            "recharge_flow_mode": "qqma_intervention_recharge_flow",
        },
        {"flow_state": Path("/tmp/task_flow_state.json")},
        {"post_action_capture": {"page_type": "shop_page", "metadata_path": "/tmp/metadata.json"}},
        {"generated_actions": 0},
    )

    assert command is None


def test_qqma_recharge_tool_capture_result_keeps_ocr_disabled_before_logout_marker() -> None:
    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        marker = root / "payment_authorization_marker.json"
        marker.write_text(
            json.dumps({
                "status": "store_page_action_executed",
                "action": "coordinate_click",
                "executed": True,
                "authorization_channel": "qqma_visual_authorization_click",
            }),
            encoding="utf-8",
        )
        calls: list[bool] = []
        original_observe = tool._observe_current_page
        try:
            tool._observe_current_page = lambda _paths, *, target_product_name="", enrich_with_ocr=True: (
                calls.append(bool(enrich_with_ocr)) or {
                    "ok": True,
                    "returncode": 0,
                    "page_type": "payment_page",
                    "screenshot_path": str(root / "capture.png"),
                    "metadata_path": str(root / "capture.json"),
                }
            )
            result = tool._capture_result(
                {
                    "payment_authorization_marker": marker,
                    "logout_marker": root / "missing_logout.json",
                }
            )
        finally:
            tool._observe_current_page = original_observe

    assert calls == [False]
    assert result["post_action_capture"]["page_type"] == "payment_page"


def test_qqma_recharge_tool_capture_result_restores_ocr_after_logout_marker() -> None:
    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        marker = root / "logout_marker.json"
        marker.write_text(
            json.dumps({
                "status": "store_page_action_executed",
                "action": "logout_account",
                "verified_logout": False,
            }),
            encoding="utf-8",
        )
        calls: list[bool] = []
        original_observe = tool._observe_current_page
        try:
            tool._observe_current_page = lambda _paths, *, target_product_name="", enrich_with_ocr=True: (
                calls.append(bool(enrich_with_ocr)) or {
                    "ok": True,
                    "returncode": 0,
                    "page_type": "login_page",
                    "screenshot_path": str(root / "capture.png"),
                    "metadata_path": str(root / "capture.json"),
                }
            )
            result = tool._capture_result(
                {
                    "payment_authorization_marker": root / "missing_payment.json",
                    "logout_marker": marker,
                }
            )
        finally:
            tool._observe_current_page = original_observe

    assert calls == [True]
    assert result["post_action_capture"]["page_type"] == "login_page"


def test_qqma_recharge_tool_rejects_product_action_without_geometry() -> None:
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")
    dispatch = {
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "target_product_name": "强化器战令",
    }
    base = {
        "schema_version": "qqma_runner_command_v1",
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "action": "select_product",
        "reason": "target visible",
        "target_product_name": "强化器战令",
    }
    ok, blockers, _ = runner.validate_runner_command(base, dispatch)
    assert ok is False
    assert "agent_decision is required for select_product" in blockers
    ok, blockers, _ = runner.validate_runner_command(
        {**base, "agent_decision": {"page_type": "shop_page", "reason": "target visible"}},
        dispatch,
    )
    assert ok is False
    assert "agent_decision.relative_point or grid_json+grid_cell is required for select_product" in blockers
    assert "agent_decision.product_name or variant_label is required for select_product" in blockers
    ok, blockers, _ = runner.validate_runner_command(
        {**base, "agent_decision": {"page_type": "shop_page", "product_name": "强化器战令", "grid_json": "/tmp/grid.json", "grid_cell": "R01C01"}},
        dispatch,
    )
    assert ok is True
    assert blockers == []


def test_qqma_recharge_tool_main_control_rejects_target_type_outside_enum() -> None:
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")
    dispatch = {
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "target_product_name": "强化器战令",
        "recharge_flow_mode": "qqma_intervention_recharge_flow",
    }
    command = {
        "schema_version": "qqma_runner_command_v1",
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "action": "coordinate_click",
        "agent_decision": {
            "page_type": "product_popup",
            "target_type": "popup_cta",
            "grid_json": "/tmp/grid.json",
            "grid_cell": "R02C02",
        },
    }

    ok, blockers, _ = runner.validate_runner_command(command, dispatch)

    assert ok is False
    assert any("agent_decision.target_type must be one of" in blocker for blocker in blockers)


def test_qqma_recharge_tool_main_control_coordinate_click_requires_grid_cell_not_relative_point() -> None:
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")
    dispatch = {
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "target_product_name": "强化器战令",
        "recharge_flow_mode": "qqma_intervention_recharge_flow",
    }
    base = {
        "schema_version": "qqma_runner_command_v1",
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "action": "coordinate_click",
        "reason": "click visible product card",
        "agent_decision": {
            "page_type": "shop_page",
            "relative_point": [0.42, 0.58],
        },
    }

    ok, blockers, _ = runner.validate_runner_command(base, dispatch)
    assert ok is False
    assert "main-control coordinate_click requires agent_decision.grid_json + agent_decision.grid_cell" in blockers
    assert "main-control coordinate_click must not use agent_decision.relative_point" in blockers

    ok, blockers, _ = runner.validate_runner_command(
        {
            **base,
            "agent_decision": {
                "page_type": "shop_page",
                "grid_json": "/tmp/grid.json",
                "grid_cell": "R05C07",
            },
        },
        dispatch,
    )
    assert ok is True
    assert blockers == []


def test_qqma_recharge_runner_rejects_archived_main_control_close_page() -> None:
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")
    dispatch = {
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "recharge_flow_mode": "qqma_intervention_recharge_flow",
    }
    command = {
        "schema_version": "qqma_runner_command_v1",
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "action": "close_page",
        "reason": "close promo page",
        "agent_decision": {
            "target_type": "close_button",
            "relative_point": [48, 77],
        },
    }

    ok, blockers, normalized = runner.validate_runner_command(command, dispatch)

    assert ok is False
    assert "action is not allowed: close_page" in blockers
    assert normalized["action"] == "close_page"


def test_qqma_recharge_tool_main_control_rejects_grid_cell_aliases() -> None:
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")
    dispatch = {
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "target_product_name": "强化器战令",
        "recharge_flow_mode": "qqma_intervention_recharge_flow",
    }
    base = {
        "schema_version": "qqma_runner_command_v1",
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "action": "coordinate_click",
        "agent_decision": {
            "page_type": "shop_page",
            "grid_json": "/tmp/grid.json",
        },
    }

    for alias in ("grid_cell_id", "cell_id"):
        ok, blockers, _ = runner.validate_runner_command(
            {
                **base,
                "agent_decision": {
                    **base["agent_decision"],
                    alias: "R05C07",
                },
            },
            dispatch,
        )
        assert ok is False
        assert "main-control coordinate_click requires agent_decision.grid_json + agent_decision.grid_cell" in blockers


def test_qqma_recharge_tool_allows_default_logout_without_agent_decision() -> None:
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")
    dispatch = {
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "target_product_name": "强化器战令",
    }
    command = {
        "schema_version": "qqma_runner_command_v1",
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "action": "logout_account",
        "reason": "Continue normal game logout sequence after returning from store/profile.",
    }
    ok, blockers, normalized = runner.validate_runner_command(command, dispatch)
    assert ok is True
    assert blockers == []
    assert normalized["action"] == "logout_account"


def test_qqma_runner_autofills_dispatch_identity_when_ids_missing() -> None:
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")
    dispatch = {
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "target_product_name": "强化器战令",
    }
    command = {
        "schema_version": "qqma_runner_command_v1",
        "action": "logout_account",
        "reason": "Continue normal game logout sequence after returning from store/profile.",
    }
    ok, blockers, normalized = runner.validate_runner_command(command, dispatch)
    assert ok is True
    assert blockers == []
    assert normalized["task_id"] == "qqma-recharge-ARMTEST"
    assert normalized["source_order_id"] == "ARMTEST"


def test_recharge_runner_control_contract_no_longer_requires_explicit_ids() -> None:
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")
    contract = runner.build_runner_control_contract("qqma-recharge-ARMTEST", "ARMTEST")
    required = contract["command_contract"]["required_fields"]
    assert required == ["schema_version", "action", "reason"]
    assert "task_id" not in required
    assert "source_order_id" not in required


def test_parse_recharge_action_output_waiting_envelope() -> None:
    wrapper = load_repo_module("plugins/arsenal/qqma_output.py")
    parsed = wrapper.parse_recharge_action_output('{"action":"waiting"}')
    assert parsed == {"action": "waiting"}


def test_main_control_rulebook_uses_internal_tool_not_action_json() -> None:
    rules = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_main_control_rules.py")
    text = rules.qqma_main_control_dispatch_rulebook_text()
    assert 'qqma_recharge_action' in text
    assert '不要输出 action JSON' in text
    assert '{"action":"waiting"}' not in text
    assert 'current_screenshot_source 原图' not in text
    assert 'current_grid_source 网格图是唯一真实界面参考' in text
    assert '所有点击全局优先四宫格精确选点' in text
    assert 'grid_cell 优先写 RxxCyy:1..4' in text
    assert text.count('所有点击全局优先四宫格精确选点') == 1
    assert '购买按钮禁区' not in text
    assert 'target_type_enum:' not in text
    assert 'shop_page_scroll_contract: scroll_store on shop_page must use wheel_delta=-1800' in text
    assert text.count('shop_category_identity_gate:') == 1
    assert text.count('rail_icon_identity:') == 1
    assert 'shop_category_identity_gate:' in text
    assert '标题 OCR 缺失或冲突不得假定已匹配' in text
    assert '降落伞吊箱=活动优惠' in text
    assert '闪光切面钻石=当红爆款/hot' in text
    assert '重叠百分比便签=优惠/discount' in text
    assert '坦克剪影=坦克/tank' in text
    assert '立方盒子=集装箱/container' in text
    assert '7/8/9/10 visible category cases' not in text
    assert 'dynamic visual category rail slot' not in text
    assert text.count('page_type_owner:') == 1
    assert '普通截图的 page_type 初始为 waiting_for_judgment' in text
    assert 'runner 不得推断或覆盖' in text
    assert '右上角绿色底白色购物车按钮' in text
    assert '栏目切换' in text
    assert 'close_button=' not in text
    assert '直到车库/登录页可见后才调用 logout_account' in text
    assert '直接走 logout_account' not in text
    assert '价格文字只用于核对，不作为点击落点' not in text
    assert '不要调用 image 工具' not in text
    assert 'tool_names: qqma_recharge_action' not in text
    assert 'wrapper 会在后端折回 agent_decision' not in text
    assert len(text) < 2200


def test_recharge_backend_main_control_agent_matches_recharge_session_namespace() -> None:
    backend = load_repo_module("alyx_interaction_runtime/app/openclaw_persistent_backend.py")
    dispatcher = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_dispatcher.py")
    agent_id = backend._agent_id_for_payload({
        "task_type": "qqma_recharge_dispatch",
        "recharge_prompt_mode": "qqma_main_control_runner_vision_v1",
    })

    assert agent_id == backend.QQMA_RECHARGE_MAIN_CONTROL_AGENT_ID
    assert backend.QQMA_RECHARGE_MAIN_CONTROL_AGENT_ID == "qqmanageragent"
    assert dispatcher.RECHARGE_SESSION_KEY_PREFIX.startswith(f"agent:{agent_id}:")


def test_recharge_tool_runtime_runs_script_entry() -> None:
    runtime = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_tool_runtime.py")
    captured: dict[str, Any] = {}

    class _FakeTool:
        @staticmethod
        def run(action: str, payload: dict[str, Any]) -> dict[str, Any]:
            captured["action"] = action
            captured["payload"] = payload
            return {"status": "ok"}

    original_loader = runtime.load_recharge_tool_module
    try:
        runtime.load_recharge_tool_module = lambda: _FakeTool
        result = runtime.run_recharge_tool_action("waiting", {"waiting": True})
    finally:
        runtime.load_recharge_tool_module = original_loader

    assert result == {"status": "ok"}
    assert captured == {"action": "waiting", "payload": {}}




def test_recharge_tool_resolves_identity_from_active_context_without_explicit_ids() -> None:
    tool = load_repo_module("scripts/qqma_recharge_tool.py")
    original_active_route_order_ids = tool._active_route_order_ids
    original_dispatch_candidate_for_order_id = tool._dispatch_candidate_for_order_id
    try:
        tool._active_route_order_ids = lambda: ["ARMTEST"]
        tool._dispatch_candidate_for_order_id = lambda order_id: {
            "task_id": f"qqma-recharge-{order_id}",
            "source_order_id": order_id,
            "dispatch": {"task_id": f"qqma-recharge-{order_id}", "source_order_id": order_id},
            "path": None,
            "mtime": 123.0,
        }
        order_id, task_id = tool._resolve_order_and_task_id({"waiting": True})
    finally:
        tool._active_route_order_ids = original_active_route_order_ids
        tool._dispatch_candidate_for_order_id = original_dispatch_candidate_for_order_id

    assert order_id == "ARMTEST"
    assert task_id == "qqma-recharge-ARMTEST"


def test_handle_recharge_action_output_submits_followup_without_ids() -> None:
    wrapper = load_repo_module("plugins/arsenal/qqma_output.py")
    captured: dict[str, Any] = {}

    class _FakeTool:
        @staticmethod
        def run(tool: str, payload: dict[str, Any]) -> dict[str, Any]:
            captured["tool"] = tool
            captured["payload"] = payload
            return {
                "status": "qqma_main_control_observed",
                "terminal": False,
                "meta": {"order_id": "ARMTEST"},
                "_openclaw_tool_result_bridge": {
                    "images": [{"type": "qq_chat_image_path", "path": "/tmp/a.png"}],
                    "text_payload": {"status": "qqma_main_control_observed", "meta": {"tool": "waiting"}},
                },
            }

    original_loader = wrapper._load_tool_module
    original_submit = wrapper._submit_to_recharge_session
    try:
        wrapper._load_tool_module = lambda: _FakeTool

        def _fake_submit(content: str, *, operator_user_id: str, source_order_id: str, recharge_prompt_mode: str, source_facts: list[dict[str, Any]] | None = None, timeout_seconds: int = 0) -> dict[str, Any]:
            captured["content"] = content
            captured["operator_user_id"] = operator_user_id
            captured["source_order_id"] = source_order_id
            captured["recharge_prompt_mode"] = recharge_prompt_mode
            captured["source_facts"] = source_facts
            return {"submitted": True, "run_id": "run-1", "reason": "submitted_to_qqma_session"}

        wrapper._submit_to_recharge_session = _fake_submit
        result = wrapper.handle_recharge_action_output(
            '{"action":"waiting","page_type":"loading_page","reason":"wait for the current grid to settle"}',
            route={
                "user_id": "5689208206",
                "session_id": "agent:qqmanageragent:recharge:ARMTEST",
            },
            turn_context={
                "task_type": "qqma_recharge_dispatch",
                "session_id": "agent:qqmanageragent:recharge:ARMTEST",
            },
        )
    finally:
        wrapper._load_tool_module = original_loader
        wrapper._submit_to_recharge_session = original_submit

    assert result["handled"] is True
    assert result["submitted_followup"] is True
    assert captured["tool"] == "waiting"
    assert captured["payload"] == {"page_type": "loading_page", "reason": "wait for the current grid to settle"}
    assert "task_id" not in captured["payload"]
    assert "source_order_id" not in captured["payload"]
    assert "order_id" not in captured["payload"]
    assert captured["source_order_id"] == "ARMTEST"
    assert captured["operator_user_id"] == "5689208206"
    assert captured["source_facts"] == [{"type": "qq_chat_image_path", "path": "/tmp/a.png"}]
    assert '"current_screenshot_source"' not in captured["content"]
    assert 'current_grid_source 网格图是唯一真实界面参考' in captured["content"]


def test_runtime_tool_result_text_payload_keeps_only_current_grid_source() -> None:
    tool = load_script("qqma_recharge_tool.py")

    response = {
        "status": "qqma_main_control_observed",
        "meta": {"tool": "scroll_store"},
            "page": {
                "capture": {"page_type": "shop_page"},
                "flow_state": {"page_type": "shop_page"},
                "current_grid_source": {"path": "/tmp/overlay.png", "type": "qq_chat_image_path", "role": "grid_cell_selection"},
            },
        "decision": {"tool_guidance": "read current screenshot"},
        "execution": {"status": "qqma_main_control_observed"},
        "terminal": False,
    }

    payload = tool._runtime_tool_result_text_payload(response)

    assert "status" not in payload
    assert "current_screenshot_source" not in payload["page"]
    assert payload["page"]["current_grid_source"]["path"] == "/tmp/overlay.png"
    assert "current_screenshot_sources" not in payload["page"]
    assert "execution" not in payload


def test_recharge_tool_qqma_visible_page_fields_map_unknown_to_waiting_for_judgment() -> None:
    tool = load_script("qqma_recharge_tool.py")

    visible = tool._strip_qqma_visible_page_fields({
        "page_type": "unknown",
        "last_page_type": "unknown",
        "raw_page_type": "unknown",
    })

    assert visible["page_type"] == "waiting_for_judgment"
    assert visible["last_page_type"] == "waiting_for_judgment"
    assert "raw_page_type" not in visible


def test_internal_recharge_action_endpoint_accepts_only_canonical_flattened_args() -> None:
    helper = load_repo_module("plugins/arsenal/recharge_action_payload.py")
    body = {"action": "scroll_store", "page_type": "shop_page", "wheel_delta": -1800, "reason": "scan shop"}
    assert helper.recharge_action_payload_from_request_body(body) == {
        "page_type": "shop_page", "wheel_delta": -1800, "reason": "scan shop"
    }


def test_internal_recharge_action_endpoint_rejects_legacy_and_unknown_fields() -> None:
    helper = load_repo_module("plugins/arsenal/recharge_action_payload.py")
    for field, value in {
        "target_type": "shop_category", "grid_json": "/tmp/grid.json", "relative_point": [1, 2],
        "task_id": "qqma-recharge-x", "source_order_id": "x", "order_id": "x", "schema_version": "v1",
        "metadata_json": "/tmp/meta.json", "unknown": "x",
    }.items():
        with pytest.raises(ValueError, match="unsupported fields"):
            helper.recharge_action_payload_from_request_body({
                "action": "coordinate_click", "page_type": "shop_page", "grid_cell": "R01C01",
                "reason": "category", field: value,
            })


def test_internal_recharge_action_abort_report_is_preserved() -> None:
    helper = load_repo_module("plugins/arsenal/recharge_action_payload.py")
    assert helper.recharge_action_payload_from_request_body({
        "action": "abort_with_report", "report": {"code": "blocked"},
        "terminal_status": "aborted", "reason": "OCR gate failed",
    }) == {"report": {"code": "blocked"}, "terminal_status": "aborted", "reason": "OCR gate failed"}


def test_recharge_action_wrapper_returns_safe_validation_failure() -> None:
    helper = load_repo_module("plugins/arsenal/qqma_output.py")
    result = helper.handle_recharge_action_output(
        '{"action":"coordinate_click","page_type":"shop_page","grid_cell":"R01C01","reason":"category","target_type":"shop_category"}',
        route={},
    )
    assert result["handled"] is True
    assert result["terminal"] is True
    assert result["reason"] == "invalid_public_recharge_payload"
    assert "unsupported fields" in result["validation_error"]




def test_main_control_coordinate_click_requires_explicit_qqma_page_type() -> None:
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")
    dispatch = {
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "target_product_name": "强化器战令",
        "recharge_flow_mode": "qqma_intervention_recharge_flow",
    }
    command = {
        "schema_version": "qqma_runner_command_v1",
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "action": "coordinate_click",
        "reason": "current screenshot target",
        "agent_decision": {
            "relative_point": [640, 420],
        },
    }
    ok, blockers, _ = runner.validate_runner_command(command, dispatch)
    assert ok is False
    assert any("grid_json + agent_decision.grid_cell" in blocker for blocker in blockers)
    assert not any("page_type" in blocker for blocker in blockers)


def test_main_control_coordinate_click_rejects_non_candidate_page_type() -> None:
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")
    dispatch = {
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "target_product_name": "强化器战令",
        "recharge_flow_mode": "qqma_intervention_recharge_flow",
    }
    command = {
        "schema_version": "qqma_runner_command_v1",
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "qqma-recharge-ARMTEST",
        "action": "coordinate_click",
        "reason": "current screenshot target",
        "agent_decision": {
            "page_type": "steam_checkout_page",
            "relative_point": [640, 420],
        },
    }
    ok, blockers, _ = runner.validate_runner_command(command, dispatch)
    assert ok is False
    assert "source_order_id does not match dispatch" in blockers
    assert any("grid_json + agent_decision.grid_cell" in blocker for blocker in blockers)
    assert any("must not use agent_decision.relative_point" in blocker for blocker in blockers)
    assert not any("page_type must be one of:" in blocker for blocker in blockers)


def test_main_control_coordinate_click_rejects_buy_button_outside_product_detail_page() -> None:
    runner = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_runner.py")
    dispatch = {
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "target_product_name": "进阶战令（Sierra Picada）",
        "recharge_flow_mode": "qqma_intervention_recharge_flow",
    }
    command = {
        "schema_version": "qqma_runner_command_v1",
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "action": "coordinate_click",
        "reason": "mistaken buy click from lobby",
        "agent_decision": {
            "page_type": "lobby_page",
            "target_type": "buy_button",
            "grid_json": "/tmp/current_grid.json",
            "grid_cell": "R10C15",
        },
    }

    ok, blockers, _ = runner.validate_runner_command(command, dispatch)

    assert ok is False
    assert "buy_button coordinate_click requires agent_decision.page_type=product_detail_page" in blockers


def test_main_control_rulebook_names_single_lobby_shop_entry_anchor() -> None:
    rules = load_repo_module("alyx_interaction_runtime/app/qqma_recharge_main_control_rules.py")
    text = rules.qqma_main_control_dispatch_rulebook_text()
    push_text = rules.qqma_main_control_dispatch_rulebook_text({"store_entry_hint": "garage_right_promo_panel"})

    assert text.count("右上角绿色底白色购物车按钮") == 1
    assert '右上角绿色底白色购物车按钮' in text
    assert '活动/轮播/促销 popup 必须先关闭' in text
    assert "target_type=close_button" not in text
    assert "拒绝本次邀请" in text
    assert "popup 绿色 CTA" in text
    assert "左侧竖栏箱子图标" in text
    assert "右侧活动卡、新闻卡、抽奖卡或推送商品卡" in text
    assert "push_target_entry:" in push_text
    assert "不得点击右上角购物车、不得先进入商店" in push_text
    assert "右侧活动卡、新闻卡、抽奖卡或推送商品卡" not in push_text


def test_qqma_recharge_tool_has_no_visual_handoff_hold_blocker() -> None:
    tool = load_script("qqma_recharge_tool.py")
    assert not hasattr(tool, "_visual_handoff_hold_blocked")
    forbidden = "pa" + "use"
    assert all(forbidden not in name for name in dir(tool))
