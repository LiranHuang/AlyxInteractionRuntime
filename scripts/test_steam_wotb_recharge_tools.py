#!/usr/bin/env python3
"""Regression checks for Steam WOTB recharge planning tools."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any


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


def test_window_placement_selects_primary_monitor_by_default() -> None:
    placement = load_script("steam_wotb_window_placement.py")
    records = [
        {"device": r"\\.\DISPLAY1", "work_rect": [1920, 0, 3840, 1080], "primary": False},
        {"device": r"\\.\DISPLAY2", "work_rect": [0, 0, 1920, 1200], "primary": True},
    ]

    selected = placement._select_target_monitor(records)

    assert selected["device"] == r"\\.\DISPLAY2"


def test_window_placement_can_pin_specific_monitor_name() -> None:
    placement = load_script("steam_wotb_window_placement.py")
    records = [
        {"device": r"\\.\DISPLAY1", "work_rect": [1920, 0, 3840, 1080], "primary": False},
        {"device": r"\\.\DISPLAY2", "work_rect": [0, 0, 1920, 1200], "primary": True},
    ]

    selected = placement._select_target_monitor(records, "DISPLAY1")

    assert selected["device"] == r"\\.\DISPLAY1"


def test_store_runner_does_not_treat_limited_bundle_as_left_rail_category() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    slot_keys = [key for key, _label in runner.SHOP_CATEGORY_SLOTS]
    assert "limited_bundle" not in slot_keys
    assert runner.category_slot_index("limited_bundle") is None
    assert runner.category_slot_index("限时礼包") is None
    assert len(runner.SHOP_CATEGORY_SLOTS) == len(runner.SHOP_CATEGORY_Y_FRACTIONS)


def test_store_runner_left_category_order_matches_live_shop() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    assert list(runner.SHOP_CATEGORY_SLOTS) == [
        ("hot", "当红爆款"),
        ("discount", "优惠"),
        ("single_discount", "单人优惠"),
        ("resource", "资源"),
        ("tank", "坦克"),
        ("gold", "金币"),
        ("premium", "高级账号"),
        ("container", "集装箱"),
    ]
    assert runner.category_slot_index("单人优惠") == 2
    assert runner.category_slot_index("container") == 7


def test_recognizer_uses_metadata_screen_id() -> None:
    recognizer = load_script("steam_wotb_screen_recognizer.py")
    with tempfile.TemporaryDirectory() as td:
        sample = Path(td) / "shop_page_sample.json"
        sample.write_text(json.dumps({"screen_id": "shop_page", "image_path": "shop.png"}), encoding="utf-8")
        observation = recognizer.recognize(sample)
    assert observation.screen_id == "shop_page"
    assert observation.confidence >= 0.5
    assert observation.method == "capture_metadata"


def test_recognizer_uses_filename_when_metadata_absent() -> None:
    recognizer = load_script("steam_wotb_screen_recognizer.py")
    with tempfile.TemporaryDirectory() as td:
        sample = Path(td) / "login_page_baseline.png"
        sample.write_bytes(b"not a real image")
        observation = recognizer.recognize(sample)
    assert observation.screen_id == "login_page"
    assert observation.confidence >= 0.5
    assert observation.method == "filename"


def test_recognizer_excludes_gold_purchase_without_usd_anchor() -> None:
    recognizer = load_script("steam_wotb_screen_recognizer.py")
    screen_id, confidence, anchors = recognizer.classify_text("金币购买 价格 1500 金币")
    assert screen_id == "unknown"
    assert confidence == 0.0
    assert anchors == ["excluded:gold_purchase"]


def test_recognizer_accepts_usd_cash_product_anchor() -> None:
    recognizer = load_script("steam_wotb_screen_recognizer.py")
    screen_id, confidence, anchors = recognizer.classify_text("Gold bundle buy price $9.99 USD")
    assert screen_id == "product_page"
    assert confidence >= 0.5
    assert "$" in anchors or "usd" in anchors


def test_recognizer_accepts_spaced_hot_shop_heading() -> None:
    recognizer = load_script("steam_wotb_screen_recognizer.py")
    screen_id, confidence, anchors = recognizer.classify_text("久生 生 当红 爆 款")
    assert screen_id == "shop_page"
    assert confidence >= 0.45
    assert "当红爆款" in anchors


def test_recognizer_does_not_treat_quantity_tokens_as_detail_page() -> None:
    recognizer = load_script("steam_wotb_screen_recognizer.py")
    screen_id, confidence, anchors = recognizer.classify_text("x1 x10 x20")
    assert screen_id == "unknown"
    assert confidence == 0.0
    assert anchors == []


def test_recognizer_classifies_popup_screen_ids() -> None:
    recognizer = load_script("steam_wotb_screen_recognizer.py")
    assert recognizer.classify_text("限时优惠 礼包详情 进阶战令 $6.99 立即购买")[0] == "product_popup"
    assert recognizer.classify_text("新闻 活动公告 更新公告")[0] == "news_popup"
    assert recognizer.classify_text("任务 每日任务 战斗任务")[0] == "task_popup"


def test_recognizer_rejects_product_metadata_without_usd_anchor() -> None:
    recognizer = load_script("steam_wotb_screen_recognizer.py")
    with tempfile.TemporaryDirectory() as td:
        sample = Path(td) / "product_page_gold.json"
        sample.write_text(
            json.dumps({"screen_id": "product_page", "note": "金币购买 1500 金币"}),
            encoding="utf-8",
        )
        observation = recognizer.recognize(sample)
    assert observation.screen_id == "unknown"
    assert observation.confidence == 0.0
    assert observation.anchors == ["excluded:gold_purchase"]


def test_recognizer_accepts_product_metadata_with_usd_anchor() -> None:
    recognizer = load_script("steam_wotb_screen_recognizer.py")
    with tempfile.TemporaryDirectory() as td:
        sample = Path(td) / "product_page_usd.json"
        sample.write_text(
            json.dumps({"screen_id": "product_page", "note": "USD cash product $9.99"}),
            encoding="utf-8",
        )
        observation = recognizer.recognize(sample)
    assert observation.screen_id == "product_page"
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


def test_batch_summary_flags_unknown_samples() -> None:
    batch = load_script("steam_wotb_recognize_samples.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "shop_page_sample.json").write_text(json.dumps({"screen_id": "shop_page"}), encoding="utf-8")
        (root / "unknown_sample.json").write_text(json.dumps({"screen_id": "unknown"}), encoding="utf-8")
        summary = batch.build_summary(root)
    assert summary["ok"] is False
    assert summary["total"] == 2
    assert summary["recognized"] == 1
    assert summary["unknown"] == 1


def test_batch_summary_ignores_grid_artifacts() -> None:
    batch = load_script("steam_wotb_recognize_samples.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "shop_page_sample.json").write_text(json.dumps({"screen_id": "shop_page"}), encoding="utf-8")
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
        (root / "shop_page_sample.json").write_text(json.dumps({"screen_id": "shop_page"}), encoding="utf-8")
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
        hwnd, captured, controls = login.wait_for_login_controls("Blitz", 0)
    finally:
        login.focus_window = original_focus
        login.capture_window_image = original_capture
        login.detect_login_controls = original_detect

    assert hwnd == 123
    assert captured is image
    assert controls is None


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
        hwnd, captured, controls = login.wait_for_login_controls("Blitz", 0)
    finally:
        login.focus_window = original_focus
        login.capture_window_image = original_capture

    assert hwnd == 123
    assert captured is image
    assert controls is not None
    assert controls.method == "dark_input_bars"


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


def test_login_once_detects_current_server_from_bottom_login_anchor() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    image = Image.new("RGB", (1280, 1000), (35, 35, 35))
    original_ocr_words = login.ocr_words
    try:
        login.ocr_words = lambda _image: [
            {"text": "服务器:", "left": 580, "top": 913, "width": 65, "height": 26, "conf": 92},
            {"text": "亚太", "left": 662, "top": 913, "width": 46, "height": 26, "conf": 94},
            {"text": "North", "left": 760, "top": 958, "width": 70, "height": 24, "conf": 90},
            {"text": "America", "left": 840, "top": 958, "width": 90, "height": 24, "conf": 90},
        ]
        detected = login.detect_login_selected_server(image)
    finally:
        login.ocr_words = original_ocr_words

    assert detected["server"] == "asia"
    assert detected["server_click_point"] == [685, 926]
    assert detected["method"] == "bottom_server_ocr"


def test_login_once_detects_na_from_bottom_english_status() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    image = Image.new("RGB", (1280, 1000), (35, 35, 35))
    original_visual = login.detect_login_selected_server_visual
    original_ocr_words = login.ocr_words
    original_crop = login.bottom_server_label_crop
    original_ocr_text = login.ocr_text
    try:
        login.detect_login_selected_server_visual = lambda _image: {
            "server": "",
            "server_click_point": [685, 925],
            "method": "bottom_server_visual_unclassified",
        }
        login.ocr_words = lambda _image: []
        login.bottom_server_label_crop = lambda _image: (None, [685, 925])
        login.ocr_text = lambda _image, psm=6: "最后登录: Akee12138 - 05/07/2026 - North America"
        detected = login.detect_login_selected_server(image)
    finally:
        login.detect_login_selected_server_visual = original_visual
        login.ocr_words = original_ocr_words
        login.bottom_server_label_crop = original_crop
        login.ocr_text = original_ocr_text

    assert detected["server"] == "na"
    assert detected["method"] == "bottom_server_status_ocr_text"


def test_login_once_does_not_click_when_login_server_anchor_is_missing() -> None:
    login = load_script("steam_wotb_login_once.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    image = Image.new("RGB", (1280, 1000), (35, 35, 35))
    calls: list[tuple] = []
    original_ocr_words = login.ocr_words
    original_click = login.click_relative
    original_single_click = login.click_single_relative
    try:
        login.ocr_words = lambda _image: []
        login.click_relative = lambda _hwnd, x, y: calls.append(("click", [x, y]))
        login.click_single_relative = lambda _hwnd, x, y: calls.append(("single_click", [x, y]))
        report = login.maybe_match_login_server(123, image, "asia")
    finally:
        login.ocr_words = original_ocr_words
        login.click_relative = original_click
        login.click_single_relative = original_single_click

    assert report["status"] == "server_detection_unavailable"
    assert report["reason"] == "login_server_anchor_not_detected_no_fallback_click"
    assert calls == []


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

    def fake_ocr_words(image):
        screen = image.info.get("screen")
        if screen == "login":
            return [{"text": current_label, "left": 662, "top": 913, "width": 46, "height": 26, "conf": 94}]
        if screen == "post_confirm_login":
            return [{"text": target_label, "left": 662, "top": 913, "width": 46, "height": 26, "conf": 94}]
        words = [{"text": "确认", "left": 992, "top": 868, "width": 46, "height": 26, "conf": 94}]
        if screen == "menu_after_drag" or (screen == "menu_before_drag" and not expect_drag):
            words.append({"text": target_label, "left": target_word[0] - 23, "top": target_word[1] - 13, "width": 46, "height": 26, "conf": 94})
        return words if screen in {"menu_before_drag", "menu_after_drag", "confirm"} else []

    calls: list[tuple] = []
    original_ocr_words = login.ocr_words
    original_click = login.click_single_relative
    original_drag = login.drag_relative
    original_capture = login.capture_window_image
    original_sleep = login.time.sleep
    try:
        login.ocr_words = fake_ocr_words
        login.click_single_relative = lambda _hwnd, x, y: calls.append(("click", [x, y]))
        login.drag_relative = lambda _hwnd, start, end: calls.append(("drag", list(start), list(end)))
        login.capture_window_image = lambda _hwnd: capture_images.pop(0)
        login.time.sleep = lambda _seconds: None
        report = login.maybe_match_login_server(123, login_image, target)
    finally:
        login.ocr_words = original_ocr_words
        login.click_single_relative = original_click
        login.drag_relative = original_drag
        login.capture_window_image = original_capture
        login.time.sleep = original_sleep

    assert report["status"] == "server_switched"
    assert report["current_server"] == current
    assert report["selected_server"] == target
    assert report["post_confirm_server"] == target
    assert report["post_confirm_detect_method"] == "bottom_server_ocr"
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
    stuck_login_image = Image.new("RGB", (1280, 1000), (35, 35, 35))
    stuck_login_image.info["screen"] = "stuck_login"

    calls: list[tuple] = []
    original_ocr_words = login.ocr_words
    original_click = login.click_single_relative
    original_drag = login.drag_relative
    original_capture = login.capture_window_image
    original_sleep = login.time.sleep
    try:
        login.ocr_words = lambda image: (
            [{"text": "欧洲", "left": 662, "top": 913, "width": 46, "height": 26, "conf": 94}]
            if image is login_image
            else [{"text": "验证地区", "left": 610, "top": 550, "width": 96, "height": 26, "conf": 94}]
        )
        login.click_single_relative = lambda _hwnd, x, y: calls.append(("click", [x, y]))
        login.drag_relative = lambda _hwnd, start, end: calls.append(("drag", list(start), list(end)))
        login.capture_window_image = lambda _hwnd: stuck_login_image
        login.time.sleep = lambda _seconds: None
        original_time = login.time.time
        ticks = iter([0, 7])
        login.time.time = lambda: next(ticks, 7)
        report = login.maybe_match_login_server(123, login_image, "asia")
    finally:
        login.ocr_words = original_ocr_words
        login.click_single_relative = original_click
        login.drag_relative = original_drag
        login.capture_window_image = original_capture
        login.time.sleep = original_sleep
        login.time.time = original_time

    assert report["status"] == "server_menu_not_opened"
    assert report["current_server"] == "eu"
    assert report["target_server"] == "asia"
    assert report["saw_region_loading"] is True
    assert report["menu_wait_seconds"] == 5.0
    assert calls == [("click", [685, 926])]


def test_login_once_waits_through_region_loading_before_menu() -> None:
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    login = load_script("steam_wotb_login_once.py")
    login_image = Image.new("RGB", (1280, 1000), (35, 35, 35))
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

    def fake_ocr_words(image):
        screen = image.info.get("screen")
        if image is login_image:
            return [{"text": "欧洲", "left": 662, "top": 913, "width": 46, "height": 26, "conf": 94}]
        if screen == "loading":
            return [{"text": "验证地区", "left": 610, "top": 550, "width": 96, "height": 26, "conf": 94}]
        if screen == "post_confirm_login":
            return [{"text": "亚太", "left": 662, "top": 913, "width": 46, "height": 26, "conf": 94}]
        words = [{"text": "确认", "left": 992, "top": 868, "width": 46, "height": 26, "conf": 94}]
        if screen == "menu":
            words.append({"text": "亚太", "left": 1017, "top": 543, "width": 46, "height": 26, "conf": 94})
        return words

    calls: list[tuple] = []
    original_ocr_words = login.ocr_words
    original_click = login.click_single_relative
    original_capture = login.capture_window_image
    original_sleep = login.time.sleep
    try:
        login.ocr_words = fake_ocr_words
        login.click_single_relative = lambda _hwnd, x, y: calls.append(("click", [x, y]))
        login.capture_window_image = lambda _hwnd: capture_images.pop(0)
        login.time.sleep = lambda _seconds: None
        report = login.maybe_match_login_server(123, login_image, "asia")
    finally:
        login.ocr_words = original_ocr_words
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

    def fake_ocr_words(image):
        screen = image.info.get("screen")
        if image is login_image:
            return [{"text": "欧洲", "left": 662, "top": 913, "width": 46, "height": 26, "conf": 94}]
        if screen == "post_confirm_login":
            return [{"text": "亚太", "left": 662, "top": 913, "width": 46, "height": 26, "conf": 94}]
        if screen in {"menu", "confirm"}:
            return [{"text": "确认", "left": 992, "top": 868, "width": 46, "height": 26, "conf": 94}]
        return []

    calls: list[tuple] = []
    original_ocr_words = login.ocr_words
    original_click = login.click_single_relative
    original_capture = login.capture_window_image
    original_sleep = login.time.sleep
    original_template = login.search_chinese_server_label_template
    try:
        login.ocr_words = fake_ocr_words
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


def test_login_once_uses_enter_fallback_when_click_submit_does_not_exit_form() -> None:
    source = (ROOT / "scripts" / "steam_wotb_login_once.py").read_text(encoding="utf-8")

    assert "def press_enter" in source
    assert "submit_enter_fallback" in source
    assert "wait_login_form_exit_after_enter" in source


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


def sample_qqa_order() -> dict:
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


def test_qqa_dispatch_gate_requires_exact_master_payment_confirmation() -> None:
    gate = load_script("steam_wotb_qqa_dispatch_gate.py")
    result = gate.evaluate_dispatch_gate(sample_qqa_order(), "确认收款 ARM202606040001")
    assert result.ok is True
    assert result.status == "dispatch_ready"
    assert result.dispatch_json is not None
    assert result.dispatch_json["payment_confirmation"]["confirmed_order_id"] == "ARM202606040001"


def test_qqa_dispatch_gate_blocks_without_master_payment_confirmation() -> None:
    gate = load_script("steam_wotb_qqa_dispatch_gate.py")
    result = gate.evaluate_dispatch_gate(sample_qqa_order(), "已收款 ARM202606040001")
    assert result.ok is False
    assert result.dispatch_json is None
    assert "master reply must exactly match: 确认收款 <ARM订单号>" in result.blockers


def test_qqa_dispatch_gate_blocks_mismatched_arm_order_id() -> None:
    gate = load_script("steam_wotb_qqa_dispatch_gate.py")
    result = gate.evaluate_dispatch_gate(sample_qqa_order(), "确认收款 ARM202606040999")
    assert result.ok is False
    assert result.dispatch_json is None
    assert any("master confirmation order id mismatch" in blocker for blocker in result.blockers)


def test_qqma_task_schema_accepts_confirmed_authorized_dispatch() -> None:
    gate = load_script("steam_wotb_qqa_dispatch_gate.py")
    schema = load_script("steam_wotb_qqma_task_schema.py")
    dispatch = gate.evaluate_dispatch_gate(sample_qqa_order(), "确认收款 ARM202606040001").dispatch_json
    assert dispatch is not None

    result = schema.validate_task(dispatch, now=datetime(2026, 6, 5, tzinfo=timezone.utc))

    assert result.ok is True
    assert result.status == "qqma_task_ready"
    assert result.normalized_task is not None
    assert result.normalized_task["schema_version"] == "steam_wotb_qqma_task_v1"
    assert result.normalized_task["qqma_recharge_session_ready"] is True


def test_qqma_task_schema_rejects_missing_payment_confirmation() -> None:
    schema = load_script("steam_wotb_qqma_task_schema.py")
    task = sample_qqa_order()

    result = schema.validate_task(task, now=datetime(2026, 6, 5, tzinfo=timezone.utc))

    assert result.ok is False
    assert result.status == "qqma_task_rejected"
    assert "payment_confirmation is required" in result.blockers


def test_qqma_task_schema_rejects_expired_order_authorization() -> None:
    gate = load_script("steam_wotb_qqa_dispatch_gate.py")
    schema = load_script("steam_wotb_qqma_task_schema.py")
    order = sample_qqa_order()
    order["order_authorization"]["expires_at"] = "2026-06-04T00:00:00+00:00"
    dispatch = gate.evaluate_dispatch_gate(order, "确认收款 ARM202606040001").dispatch_json
    assert dispatch is not None

    result = schema.validate_task(dispatch, now=datetime(2026, 6, 5, tzinfo=timezone.utc))

    assert result.ok is False
    assert "order_authorization.expires_at must be in the future" in result.blockers


def test_qqma_task_schema_rejects_raw_credentials() -> None:
    gate = load_script("steam_wotb_qqa_dispatch_gate.py")
    schema = load_script("steam_wotb_qqma_task_schema.py")
    order = sample_qqa_order()
    order["username"] = "user@example.com"
    dispatch = gate.evaluate_dispatch_gate(order, "确认收款 ARM202606040001").dispatch_json
    assert dispatch is not None

    result = schema.validate_task(dispatch, now=datetime(2026, 6, 5, tzinfo=timezone.utc))

    assert result.ok is False
    assert "raw username/password fields are not allowed; use secret refs" in result.blockers


def test_safe_action_plan_maps_grid_cell_to_window_point() -> None:
    planner = load_script("steam_wotb_safe_action_plan.py")
    grid = {"cells": [{"id": "R01C01", "center": [10, 20]}]}
    metadata = {"screen_id": "shop_page", "window_rect": [100, 200, 800, 600], "note": "shop landing"}
    plan = planner.build_plan("open_shop_filter", "R01C01", grid, metadata, dry_run=True)
    assert plan.ok is True
    assert plan.relative_center == [10, 20]
    assert plan.absolute_point == [110, 220]


def test_safe_action_plan_maps_relative_point_to_window_point() -> None:
    planner = load_script("steam_wotb_safe_action_plan.py")
    metadata = {"screen_id": "shop_page", "window_rect": [100, 200, 800, 600], "note": "shop landing"}
    plan = planner.build_plan(
        "open_shop_category",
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
    metadata = {"screen_id": "shop_page", "window_rect": [100, 200, 800, 600]}
    plan = planner.build_plan("click_buy_button", "R01C01", grid, metadata, dry_run=True)
    assert plan.ok is False
    assert "action text contains purchase/payment term" in plan.blockers


def test_safe_action_plan_blocks_login_without_explicit_permission() -> None:
    planner = load_script("steam_wotb_safe_action_plan.py")
    grid = {"cells": [{"id": "R01C01", "center": [10, 20]}]}
    metadata = {"screen_id": "login_page", "window_rect": [100, 200, 800, 600]}
    plan = planner.build_plan("click_login_button", "R01C01", grid, metadata, dry_run=True)
    assert plan.ok is False
    assert "login action requires --allow-login-clicks" in plan.blockers


def test_safe_action_plan_allows_login_with_explicit_permission() -> None:
    planner = load_script("steam_wotb_safe_action_plan.py")
    grid = {"cells": [{"id": "R01C01", "center": [10, 20]}]}
    metadata = {"screen_id": "login_page", "window_rect": [100, 200, 800, 600]}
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
        "screen_id": "lobby_page",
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


def test_store_runner_normalizes_lobby_shop_entry_to_cart_anchor() -> None:
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    runner = load_script("steam_wotb_store_page_runner.py")
    with tempfile.TemporaryDirectory() as d:
        image_path = Path(d) / "lobby_with_cart.png"
        image = Image.new("RGB", (1000, 600), (26, 32, 34))
        draw = ImageDraw.Draw(image)
        draw.rectangle([900, 20, 980, 80], fill=(24, 170, 45))
        draw.rectangle([950, 18, 980, 48], fill=(230, 25, 25))
        image.save(image_path)

        action = runner.build_store_page_action(
            {"target_product_name": "周年庆强化器战令", "expected_usd_price": "19.99"},
            {
                "action": "continue_to_shop",
                "agent_decision": {
                    "screen_id": "lobby_page",
                    "relative_point": [650, 30],
                    "reason": "open shop from lobby",
                },
            },
            {"screen_id": "lobby_page", "image_path": str(image_path), "window_rect": [100, 200, 1000, 600]},
            execute=False,
        )

    assert action.blockers == []
    assert action.relative_point == [945, 40]
    assert action.absolute_point == [1045, 240]


def test_store_runner_keeps_push_panel_lobby_entry_point() -> None:
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    runner = load_script("steam_wotb_store_page_runner.py")
    with tempfile.TemporaryDirectory() as d:
        image_path = Path(d) / "lobby_with_cart.png"
        image = Image.new("RGB", (1280, 768), (26, 32, 34))
        draw = ImageDraw.Draw(image)
        draw.rectangle([1160, 20, 1250, 90], fill=(24, 170, 45))
        draw.rectangle([1210, 18, 1250, 55], fill=(230, 25, 25))
        image.save(image_path)

        action = runner.build_store_page_action(
            {
                "target_product_name": "扩展战令（Sierra Picada）",
                "expected_usd_price": "19.99",
                "store_entry_hint": "garage_right_promo_panel",
            },
            {
                "action": "continue_to_shop",
                "agent_decision": {
                    "screen_id": "lobby_page",
                    "target_category": "push",
                    "relative_point": [1120, 296],
                    "reason": "open push panel from garage",
                },
            },
            {"screen_id": "lobby_page", "image_path": str(image_path), "window_rect": [100, 200, 1280, 768]},
            execute=False,
        )

    assert action.blockers == []
    assert action.relative_point == [1120, 296]
    assert action.absolute_point == [1220, 496]


def test_store_runner_does_not_normalize_resource_plus_as_shop_cart() -> None:
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    runner = load_script("steam_wotb_store_page_runner.py")
    with tempfile.TemporaryDirectory() as d:
        image_path = Path(d) / "lobby_with_resource_plus.png"
        image = Image.new("RGB", (1000, 600), (26, 32, 34))
        draw = ImageDraw.Draw(image)
        draw.rectangle([930, 20, 980, 78], fill=(24, 170, 45))
        image.save(image_path)

        action = runner.build_store_page_action(
            {"target_product_name": "周年庆强化器战令", "expected_usd_price": "19.99"},
            {
                "action": "continue_to_shop",
                "agent_decision": {
                    "screen_id": "lobby_page",
                    "relative_point": [650, 30],
                    "reason": "open shop from lobby",
                },
            },
            {"screen_id": "lobby_page", "image_path": str(image_path), "window_rect": [100, 200, 1000, 600]},
            execute=False,
        )

    assert action.ok is False
    assert "runner shop cart visual anchor missing" in action.blockers


def test_store_runner_rejects_top_right_cart_continue_on_shop_page() -> None:
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    runner = load_script("steam_wotb_store_page_runner.py")
    with tempfile.TemporaryDirectory() as d:
        image_path = Path(d) / "shop_with_cart_badge.png"
        image = Image.new("RGB", (1000, 600), (26, 32, 34))
        draw = ImageDraw.Draw(image)
        draw.rectangle([950, 18, 980, 48], fill=(230, 25, 25))
        image.save(image_path)

        action = runner.build_store_page_action(
            {"target_product_name": "周年庆强化器战令", "expected_usd_price": "19.99"},
            {
                "action": "continue_to_shop",
                "agent_decision": {
                    "screen_id": "shop_page",
                    "relative_point": [950, 40],
                    "reason": "open shop again",
                },
            },
            {"screen_id": "shop_page", "image_path": str(image_path), "window_rect": [100, 200, 1000, 600]},
            execute=False,
        )

    assert action.ok is False
    assert any("already on shop_page; top-right cart is not a shop entry here" in blocker for blocker in action.blockers)


def test_safe_action_plan_blocks_gold_only_product() -> None:
    planner = load_script("steam_wotb_safe_action_plan.py")
    grid = {"cells": [{"id": "R01C01", "center": [10, 20]}]}
    metadata = {
        "screen_id": "product_page",
        "window_rect": [100, 200, 800, 600],
        "note": "金币购买 1500 金币",
    }
    plan = planner.build_plan("select_product_card", "R01C01", grid, metadata, dry_run=True)
    assert plan.ok is False
    assert "gold-only product action is forbidden" in plan.blockers


def test_purchase_planner_matches_usd_product_by_name_and_price() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
        {
            "screen_id": "shop_page",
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


def test_purchase_planner_product_popup_requires_order_match() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
        {
            "screen_id": "product_popup",
            "products": [
                {"product_name": "进阶战令", "price_text": "$6.99", "center": [620, 430]},
            ],
        },
    )
    assert plan.ok is True
    assert plan.next_command == "click_product_buy"
    assert "product popup matches order target" in plan.reason

    wrong = planner.build_plan(
        {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
        {
            "screen_id": "product_popup",
            "products": [
                {"product_name": "其他礼包", "price_text": "$6.99", "center": [620, 430]},
            ],
        },
    )
    assert wrong.ok is False
    assert wrong.next_command == "advance_runner"


def test_purchase_planner_does_not_select_from_ocr_title_without_usd_price() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "陌生人小队", "max_usd_price": "34.99"},
        {
            "screen_id": "shop_page",
            "shop_column": "集装箱",
            "ocr_words": [
                {"text": "幸运VIII级", "left": 210, "top": 672, "width": 116, "height": 28},
                {"text": "陌生", "left": 554, "top": 672, "width": 58, "height": 28},
                {"text": "人", "left": 616, "top": 672, "width": 26, "height": 28},
                {"text": "小", "left": 646, "top": 672, "width": 26, "height": 28},
                {"text": "队", "left": 676, "top": 672, "width": 26, "height": 28},
            ],
        },
    )
    assert plan.ok is True
    assert plan.next_command == "continue_to_shop"
    assert plan.matched_candidate is None
    assert not any(candidate.source == "ocr_words_target_title" for candidate in plan.candidates)


def test_purchase_planner_does_not_select_container_title_with_normalized_quantity_ocr() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "“超赞！”集装箱 x10", "max_usd_price": "69.99"},
        {
            "screen_id": "shop_page",
            "shop_column": "集装箱",
            "ocr_words": [
                {"text": "集装箱", "left": 180, "top": 672, "width": 72, "height": 28},
                {"text": "X10", "left": 258, "top": 672, "width": 42, "height": 28},
            ],
        },
    )
    assert plan.ok is True
    assert plan.next_command == "continue_to_shop"
    assert plan.matched_candidate is None
    assert not any(candidate.source == "ocr_words_target_title" for candidate in plan.candidates)


def test_purchase_planner_does_not_select_container_title_keyword_without_usd_ocr() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "“超赞！”集装箱 x10", "max_usd_price": "69.99"},
        {
            "screen_id": "shop_page",
            "shop_column": "集装箱",
            "ocr_words": [
                {"text": "超赞", "left": 180, "top": 672, "width": 52, "height": 28},
                {"text": "集装箱", "left": 236, "top": 672, "width": 72, "height": 28},
            ],
        },
    )
    assert plan.ok is True
    assert plan.next_command == "continue_to_shop"
    assert plan.matched_candidate is None
    assert not any(candidate.source == "ocr_words_target_title" for candidate in plan.candidates)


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
        {"screen_id": "shop_page", "shop_column": "优惠", "products": products},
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
        {"screen_id": "shop_page", "shop_column": "优惠", "products": products},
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
            "screen_id": "shop_page",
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
            "screen_id": "shop_page",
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
            "screen_id": "shop_page",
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
            "screen_id": "shop_page",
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
            "screen_id": "shop_page",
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
            "screen_id": "shop_page",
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
            "screen_id": "shop_page",
            "shop_column": "优惠",
            "products": [
                {"product_name": "进阶战令", "price_text": "$6.99", "center": [620, 430]},
            ],
        },
    )

    assert plan.next_command == "select_product"
    assert plan.matched_candidate is not None


def test_purchase_planner_does_not_match_container_title_from_single_digit_ocr() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "“超赞！”集装箱 x10", "max_usd_price": "69.99"},
        {
            "screen_id": "shop_page",
            "shop_column": "集装箱",
            "ocr_words": [
                {"text": "0", "left": 180, "top": 672, "width": 16, "height": 28},
            ],
        },
    )
    assert plan.next_command == "continue_to_shop"
    assert plan.matched_candidate is None


def test_purchase_planner_does_not_select_gold_by_title_substring_without_price() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "500金币", "max_usd_price": "0.99"},
        {
            "screen_id": "shop_page",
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
            "screen_id": "product_detail_page",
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
            "screen_id": "shop_page",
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


def test_purchase_planner_holds_gold_card_without_purchase_page_switcher_after_scan() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "X Kampfpanzer", "max_usd_price": "34.99"},
        {
            "screen_id": "shop_page",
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
    assert plan.ok is False
    assert plan.next_command == "advance_runner"
    assert not plan.candidates


def test_purchase_planner_opens_detail_on_lucky_variant_family_entry() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "幸运VI级", "max_usd_price": "8.99"},
        {
            "screen_id": "shop_page",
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


def test_purchase_planner_does_not_abort_on_unrelated_lucky_family_entry() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
        {
            "screen_id": "shop_page",
            "shop_column": "集装箱",
            "scanned_columns": ["集装箱"],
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
    assert plan.next_command == "continue_to_shop"
    assert plan.reason == "scan next shop column: 当红爆款"
    assert not plan.candidates


def test_purchase_planner_opens_detail_on_sierra_battle_order_family_entry() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "进阶战令（Sierra Picada）", "max_usd_price": "6.99"},
        {
            "screen_id": "shop_page",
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


def test_purchase_planner_opens_detail_on_anniversary_pass_family_entry() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "周年庆任务战令", "max_usd_price": "14.99"},
        {
            "screen_id": "shop_page",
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
            "screen_id": "product_detail_page",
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
            "screen_id": "product_detail_page",
            "product_name": "幸运V级",
            "price_text": "$6.99",
            "relative_center": [1485, 1195],
        },
    )
    assert plan.ok is True
    assert plan.next_command == "select_product"
    assert plan.matched_candidate.product_name == "幸运V级"


def test_purchase_planner_switches_shop_columns_until_match() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
        {"screen_id": "shop_page", "shop_column": "当红爆款", "scanned_columns": ["当红爆款"]},
    )
    assert plan.ok is True
    assert plan.next_command == "continue_to_shop"
    assert plan.reason == "scan next shop column: 优惠"


def test_purchase_planner_skips_league_shop_column() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
        {
            "screen_id": "shop_page",
            "shop_column": "金币",
            "scanned_columns": ["当红爆款", "优惠", "单人优惠", "资源", "坦克", "金币", "联赛"],
        },
    )
    assert plan.ok is True
    assert plan.next_command == "continue_to_shop"
    assert plan.reason == "scan next shop column: 高级账号"
    assert "联赛" not in planner.SHOP_COLUMNS


def test_purchase_planner_logs_out_payment_page_without_order_authorization() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
        {"screen_id": "payment_page", "product_name": "进阶战令", "price_text": "$6.99"},
    )
    assert plan.ok is True
    assert plan.next_command == "logout_account"
    assert plan.payment_gate_policy == "qqma_verified_confirm_payment_required"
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
        {"screen_id": "payment_page", "product_name": "进阶战令", "price_text": "$6.99"},
    )
    assert plan.ok is True
    assert plan.next_command == "logout_account"
    assert "live final purchase execution not authorized" in plan.reason


def test_purchase_planner_auto_confirms_only_with_live_final_execution() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {
            "target_product_name": "进阶战令",
            "max_usd_price": "6.99",
            "payment_confirmation": {"confirmed": True},
            "order_authorization": {"authorized": True},
            "final_purchase_execution": {"authorized": True, "mode": "live"},
        },
        {"screen_id": "payment_page", "product_name": "进阶战令", "price_text": "$6.99"},
    )
    assert plan.ok is True
    assert plan.next_command == "confirm_payment"
    assert plan.payment_gate_policy == "auto_after_dual_signal_order_authorization_and_live_final_execution"


def test_purchase_planner_matches_payment_page_rapidocr_table_row() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {
            "target_product_name": "SPHT集装箱 x10",
            "max_usd_price": "49.99",
            "payment_confirmation": {"confirmed": True},
            "order_authorization": {"authorized": True},
            "final_purchase_execution": {"authorized": True, "mode": "live", "skip_click_execution": True},
        },
        {
            "screen_id": "payment_page",
            "ocr_words": [
                {"text": "我的Steam钱包（$323.72USD)", "left": 1091, "top": 842, "width": 361, "height": 30, "source": "primary_ocr_rapidocr"},
                {"text": "数量", "left": 373, "top": 1140, "width": 60, "height": 35, "source": "primary_ocr_rapidocr"},
                {"text": "名称", "left": 474, "top": 1140, "width": 61, "height": 36, "source": "primary_ocr_rapidocr"},
                {"text": "价格", "left": 1614, "top": 1140, "width": 60, "height": 36, "source": "primary_ocr_rapidocr"},
                {"text": "1", "left": 375, "top": 1194, "width": 22, "height": 25, "source": "primary_ocr_rapidocr"},
                {"text": "SPHT集装箱", "left": 476, "top": 1189, "width": 148, "height": 35, "source": "primary_ocr_rapidocr"},
                {"text": "$49.99USD", "left": 1518, "top": 1192, "width": 152, "height": 28, "source": "primary_ocr_rapidocr"},
                {"text": "小计：", "left": 407, "top": 1307, "width": 66, "height": 35, "source": "primary_ocr_rapidocr"},
                {"text": "$49.99 USD", "left": 1485, "top": 1313, "width": 152, "height": 28, "source": "primary_ocr_rapidocr"},
            ],
        },
    )
    assert plan.ok is True
    assert plan.next_command == "confirm_payment"
    assert plan.matched_candidate is not None
    assert plan.matched_candidate.product_name == "SPHT集装箱"
    assert plan.matched_candidate.price_usd == 49.99
    assert plan.matched_candidate.source.startswith("payment_page_ocr_words")


def test_purchase_planner_rejects_payment_page_without_dual_signal() -> None:
    planner = load_script("steam_wotb_purchase_planner.py")
    plan = planner.build_plan(
        {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
        {"screen_id": "payment_page", "product_name": "其他礼包", "price_text": "$6.99"},
    )
    assert plan.ok is False
    assert plan.next_command == "logout_account"
    assert "dual-signal" in plan.reason


def test_store_page_runner_allows_agent_verified_payment_override() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")

    @dataclass
    class FakePlan:
        ok: bool = True
        screen_id: str = "payment_page"
        next_command: str = "logout_account"
        reason: str = "fake planner cannot verify OCR payment signal"
        candidates: list | None = None
        matched_candidate: object = None
        blockers: list | None = None
        payment_gate_policy: str = "qqma_verified_confirm_payment_required"
        planned_at: str = "2026-06-27T00:00:00+00:00"

        def __post_init__(self):
            self.candidates = [] if self.candidates is None else self.candidates
            self.blockers = [] if self.blockers is None else self.blockers

    class FakePlanner:
        @staticmethod
        def build_plan(_dispatch, _metadata):
            return FakePlan()

    original = runner.load_module
    runner.load_module = lambda *_args, **_kwargs: FakePlanner
    try:
        report = runner.build_store_page_action(
            {
                "target_product_name": "周年庆强化器战令",
                "expected_usd_price": "19.99",
                "payment_confirmation": {"confirmed": True},
                "order_authorization": {"authorized": True},
                "final_purchase_execution": {"authorized": True, "mode": "live", "skip_click_execution": True},
            },
            {
                "action": "confirm_payment",
                "agent_decision": {
                    "screen_id": "payment_page",
                    "product_name": "强化器战令",
                    "price_text": "$19.99",
                    "relative_point": [1080, 820],
                },
            },
            {"screen_id": "payment_page", "window_rect": [100, 200, 1200, 900]},
            execute=False,
        )
    finally:
        runner.load_module = original

    assert report.ok is True
    assert report.purchase_plan["next_command"] == "confirm_payment"
    assert report.purchase_plan["authorization_channel"] == "agent_verified_payment_override"
    assert report.purchase_plan["skip_click_execution"] is True
    assert report.purchase_plan["agent_decision_override"]["price_text"] == "$19.99"


def test_store_page_runner_payment_confirm_overrides_weak_non_payment_screen_guess() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")

    @dataclass
    class FakePlan:
        ok: bool = True
        screen_id: str = "lobby_page"
        next_command: str = "logout_account"
        reason: str = "fake planner trusted weak local screen guess"
        candidates: list | None = None
        matched_candidate: object = None
        blockers: list | None = None
        payment_gate_policy: str = "qqma_verified_confirm_payment_required"
        planned_at: str = "2026-06-27T00:00:00+00:00"

        def __post_init__(self):
            self.candidates = [] if self.candidates is None else self.candidates
            self.blockers = [] if self.blockers is None else self.blockers

    class FakePlanner:
        @staticmethod
        def build_plan(_dispatch, _metadata):
            return FakePlan()

    original = runner.load_module
    runner.load_module = lambda *_args, **_kwargs: FakePlanner
    try:
        report = runner.build_store_page_action(
            {
                "target_product_name": "周年庆强化器战令",
                "expected_usd_price": "19.99",
                "payment_confirmation": {"confirmed": True},
                "order_authorization": {"authorized": True},
                "final_purchase_execution": {"authorized": True, "mode": "live", "skip_click_execution": True},
            },
            {
                "action": "confirm_payment",
                "agent_decision": {
                    "screen_id": "payment_page",
                    "product_name": "强化器战令",
                    "price_text": "$19.99",
                    "relative_point": [1080, 820],
                    "reason": "QQMA sees Steam checkout for the exact product and price",
                },
            },
            {
                "screen_id": "lobby_page",
                "screen_inference": {"method": "window_capture_fallback", "confidence": 0.35},
                "window_rect": [100, 200, 1200, 900],
            },
            execute=False,
        )
    finally:
        runner.load_module = original

    assert report.ok is True
    assert report.screen_id == "payment_page"
    assert report.purchase_plan["next_command"] == "confirm_payment"
    assert report.purchase_plan["authorization_channel"] == "agent_verified_payment_override"
    assert report.purchase_plan["skip_click_execution"] is True


def test_store_page_runner_payment_override_requires_order_authorization() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "周年庆强化器战令", "expected_usd_price": "19.99"},
        {
            "action": "confirm_payment",
            "agent_decision": {
                "screen_id": "payment_page",
                "product_name": "强化器战令",
                "price_text": "$19.99",
                "relative_point": [1080, 820],
            },
        },
        {"screen_id": "payment_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert report.ok is False
    assert any("planner did not authorize payment execution" in blocker for blocker in report.blockers)


def test_store_page_runner_refuses_shop_column_without_agent_decision() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
        {"action": "continue_to_shop"},
        {
            "screen_id": "shop_page",
            "shop_column": "当红爆款",
            "scanned_columns": ["当红爆款"],
            "window_rect": [100, 200, 1200, 900],
        },
        execute=False,
    )
    assert report.ok is False
    assert report.executed is False
    assert "agent decision relative_point missing" in report.blockers
    assert "agent decision screen_id missing" not in report.blockers


def test_store_page_runner_executes_lobby_shop_agent_decision() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "lobby_with_cart.png"
        image = Image.new("RGB", (1200, 900), (26, 32, 34))
        draw = ImageDraw.Draw(image)
        draw.rectangle([1100, 18, 1188, 92], fill=(24, 170, 45))
        draw.rectangle([1150, 16, 1188, 54], fill=(230, 25, 25))
        image.save(image_path)
        report = runner.build_store_page_action(
            {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
            {
                "action": "continue_to_shop",
                "agent_decision": {
                    "screen_id": "lobby_page",
                    "intent": "open_shop",
                    "relative_point": [1145, 70],
                },
            },
            {
                "screen_id": "lobby_page",
                "window_rect": [100, 200, 1200, 900],
                "image_path": str(image_path),
            },
            execute=False,
        )
    assert report.ok is True
    assert report.relative_point != [1145, 70]
    assert report.relative_point[0] >= 1080
    assert report.absolute_point[0] >= 1180


def test_store_page_runner_maps_agent_grid_cell_to_click_point() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    with tempfile.TemporaryDirectory() as td:
        grid_path = Path(td) / "shop_grid.json"
        grid_path.write_text(json.dumps({
            "cells": [
                {"id": "R07C10", "center": [950, 650]},
            ],
        }), encoding="utf-8")
        report = runner.build_store_page_action(
            {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
            {
                "action": "continue_to_shop",
                "agent_decision": {
                    "screen_id": "lobby_page",
                    "intent": "open_shop",
                    "grid_json": str(grid_path),
                    "grid_cell": "R07C10",
                    "reason": "QQMA read current grid overlay and selected the shop button cell",
                },
            },
            {
                "screen_id": "lobby_page",
                "window_rect": [100, 200, 1200, 900],
                "image_path": "lobby.png",
            },
            execute=False,
        )
    assert report.ok is False
    assert "runner shop cart visual anchor missing" in report.blockers


def test_store_page_runner_lobby_shop_entry_is_not_double_clicked() -> None:
    source = (ROOT / "scripts" / "steam_wotb_store_page_runner.py").read_text(encoding="utf-8")
    assert "2 if lobby_to_shop else 1" not in source
    assert "click_point_repeated(exec_point, 1, hwnd=hwnd)" in source


def test_store_page_runner_executes_shop_category_agent_decision() -> None:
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
        for y in (190, 270, 350, 430, 510, 590, 690, 770):
            draw.ellipse([45, y, 90, y + 45], fill=(230, 232, 234))
        image.save(image_path)
        report = runner.build_store_page_action(
            {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
            {
                "action": "open_shop_category",
                "agent_decision": {
                    "screen_id": "shop_page",
                    "target_category": "优惠",
                    "relative_point": [74, 272],
                },
            },
            {
                "screen_id": "shop_page",
                "image_path": str(image_path),
                "window_rect": [10, 20, 1200, 900],
            },
            execute=False,
        )
    assert report.ok is True
    assert report.selected_column == "优惠"
    assert report.relative_point == [66, 282]
    assert report.absolute_point == [76, 302]


def test_store_page_runner_boosts_small_scroll_steps() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "500金币", "max_usd_price": "0.99"},
        {
            "action": "scroll_store",
            "agent_decision": {
                "screen_id": "shop_page",
                "relative_point": [900, 700],
                "wheel_delta": -720,
            },
        },
        {"screen_id": "shop_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert report.ok is True
    assert report.wheel_delta == -2400

    payment_report = runner.build_store_page_action(
        {"target_product_name": "500金币", "max_usd_price": "0.99"},
        {
            "action": "scroll_store",
            "agent_decision": {
                "screen_id": "payment_page",
                "relative_point": [900, 700],
                "wheel_delta": -720,
            },
        },
        {"screen_id": "payment_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert payment_report.ok is False
    assert payment_report.wheel_delta == -2400
    assert any("payment page scrolling is disabled" in blocker for blocker in payment_report.blockers)

    precise_report = runner.build_store_page_action(
        {"target_product_name": "500金币", "max_usd_price": "0.99"},
        {
            "action": "scroll_store",
            "agent_decision": {
                "screen_id": "shop_page",
                "relative_point": [900, 700],
                "wheel_delta": -720,
                "precise_scroll": True,
            },
        },
        {"screen_id": "shop_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert precise_report.ok is True
    assert precise_report.wheel_delta == -720


def test_store_page_runner_blocks_payment_page_scroll() -> None:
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
                    "screen_id": "payment_page",
                    "relative_point": [980, 760],
                    "wheel_delta": -720,
                },
            },
            {
                "screen_id": "payment_page",
                "window_rect": [313, 0, 1816, 1290],
                "image_path": str(image_path),
            },
            execute=False,
        )
    assert report.ok is False
    assert report.wheel_delta == -2400
    assert report.scroll_method == "mouse_wheel"
    assert any("payment page scrolling is disabled" in blocker for blocker in report.blockers)


def test_store_page_runner_agent_screen_overrides_weak_payment_screen_guess() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "幸运VII级", "max_usd_price": "11.99"},
        {
            "action": "scroll_store",
            "agent_decision": {
                "screen_id": "lobby_page",
                "relative_point": [1080, 820],
                "wheel_delta": -1200,
                "reason": "mistakenly treat Steam checkout as lobby",
            },
        },
        {
            "screen_id": "payment_page",
            "screen_inference": {"method": "steam_checkout_visual", "confidence": 0.42},
            "window_rect": [100, 200, 1200, 900],
        },
        execute=False,
    )
    assert report.ok is True
    assert report.screen_id == "lobby_page"
    assert report.scroll_method == "mouse_wheel"


def test_store_page_runner_allows_bounded_payment_authorize_reveal() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "Titan JPanther II 集装箱 x20", "max_usd_price": "49.99"},
        {
            "action": "reveal_payment_authorize",
            "agent_decision": {
                "screen_id": "payment_page",
                "relative_point": [980, 760],
                "wheel_delta": -360,
                "reason": "expose Steam authorize button without clicking it",
            },
        },
        {"screen_id": "payment_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert report.ok is True
    assert report.wheel_delta == -360
    assert report.scroll_method == "payment_authorize_small_wheel"
    assert report.relative_point == [980, 760]
    assert report.absolute_point == [1080, 960]


def test_store_page_runner_payment_reveal_overrides_weak_non_payment_screen_guess() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "Titan JPanther II 集装箱 x20", "max_usd_price": "49.99"},
        {
            "action": "reveal_payment_authorize",
            "agent_decision": {
                "screen_id": "payment_page",
                "relative_point": [980, 760],
                "wheel_delta": -360,
                "reason": "QQMA sees Steam checkout and needs to reveal authorize button",
            },
        },
        {
            "screen_id": "lobby_page",
            "screen_inference": {"method": "window_capture_fallback", "confidence": 0.35},
            "window_rect": [100, 200, 1200, 900],
        },
        execute=False,
    )
    assert report.ok is True
    assert report.screen_id == "payment_page"
    assert report.scroll_method == "payment_authorize_small_wheel"
    assert report.relative_point == [980, 760]


def test_store_page_runner_clamps_large_payment_authorize_reveal() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "Titan JPanther II 集装箱 x20", "max_usd_price": "49.99"},
        {
            "action": "reveal_payment_authorize",
            "agent_decision": {
                "screen_id": "payment_page",
                "relative_point": [980, 760],
                "wheel_delta": -2400,
                "reason": "unsafe large payment page scroll",
            },
        },
        {"screen_id": "payment_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert report.ok is True
    assert report.scroll_method == "payment_authorize_small_wheel"
    assert report.wheel_delta == -360
    assert not any("reveal_payment_authorize wheel_delta exceeds safe small-step limit" in blocker for blocker in report.blockers)


def test_store_page_runner_allows_payment_page_manual_view_adjust() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "陌生人小队", "max_usd_price": "34.99"},
        {
            "action": "adjust_view",
            "agent_decision": {
                "screen_id": "payment_page",
                "relative_point": [980, 560],
                "wheel_delta": 360,
                "reason": "bring product name back into view for dual-signal payment verification",
            },
        },
        {"screen_id": "payment_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert report.ok is True
    assert report.wheel_delta == 360
    assert report.scroll_method == "manual_view_adjust"
    assert report.absolute_point == [1080, 760]


def test_store_page_runner_blocks_large_payment_page_manual_view_adjust() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "陌生人小队", "max_usd_price": "34.99"},
        {
            "action": "adjust_view",
            "agent_decision": {
                "screen_id": "payment_page",
                "relative_point": [980, 560],
                "wheel_delta": 960,
                "reason": "unsafe payment page adjustment",
            },
        },
        {"screen_id": "payment_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert report.ok is False
    assert any("adjust_view wheel_delta exceeds safe limit: 480" in blocker for blocker in report.blockers)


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
                    "screen_id": "product_detail_page",
                    "reason": "wrong detail page shows 15500金币 $41.99; return to shop and reselect 500金币",
                },
            },
            {"screen_id": "product_detail_page", "window_rect": [631, 216, 1298, 1007], "image_path": str(image_path)},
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
                    "screen_id": "lobby_page",
                    "reason": "purchase success observed; disconnect account from WOTB garage settings",
                },
            },
            {"screen_id": "lobby_page", "window_rect": [100, 200, 1200, 900], "image_path": str(image_path)},
            execute=False,
        )

    assert report.ok is True
    assert report.relative_point == [55, 76]
    assert report.absolute_point == [155, 276]
    assert report.purchase_plan["logout_sequence"]["left_rail_scroll_start"] == [59, 738]
    assert report.purchase_plan["logout_sequence"]["left_rail_scroll_end"] == [59, 495]
    assert report.purchase_plan["logout_sequence"]["settings_gear"] == [60, 831]
    assert report.purchase_plan["logout_sequence"]["disconnect_button"] == [990, 580]
    assert "payment_overlay_close" not in report.purchase_plan["logout_sequence"]
    assert "left_rail_expand" not in report.purchase_plan["logout_sequence"]
    assert report.purchase_plan["logout_return_back_clicks"] == 0


def test_store_page_runner_logout_back_clicks_follow_screen_id_contract() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")

    assert runner.logout_return_back_clicks("product_detail_page") == 2
    assert runner.logout_return_back_clicks("product_page") == 2
    assert runner.logout_return_back_clicks("shop_page") == 1
    assert runner.logout_return_back_clicks("lobby_page") == 0
    assert runner.logout_return_back_clicks("profile_page") == 1
    assert runner.logout_return_back_clicks("training_room_page") == 1
    assert runner.logout_return_back_clicks("payment_page") == 0


def test_store_page_runner_logout_execution_back_click_counts_by_screen_id() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    cases = {
        "product_detail_page": 2,
        "product_page": 2,
        "shop_page": 1,
        "lobby_page": 0,
        "profile_page": 1,
        "training_room_page": 1,
    }
    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "logout_screen.png"
        Image.new("RGB", (1200, 900), (25, 28, 30)).save(image_path)
        original_drag_point = runner.drag_point
        original_click_point_repeated = runner.click_point_repeated
        original_sleep = runner.time.sleep
        try:
            for screen_id, expected_back_clicks in cases.items():
                calls: list[tuple[str, list[int], int | None]] = []
                runner.drag_point = lambda start, end, hwnd=None, **_kwargs: calls.append(("drag", start, end))
                runner.click_point_repeated = lambda point, count, hwnd=None: calls.append(("click", point, count))
                runner.time.sleep = lambda _seconds: None

                metadata = {
                    "screen_id": screen_id,
                    "window_rect": [100, 200, 1300, 1100],
                    "image_path": str(image_path),
                }
                runner.execute_game_logout_sequence(metadata, {"screen_id": screen_id}, hwnd=None)

                first_drag = next(index for index, call in enumerate(calls) if call[0] == "drag")
                assert calls[:first_drag] == [("click", [160, 293], 1)] * expected_back_clicks
                assert calls[first_drag:first_drag + 2] == [
                    ("drag", [164, 1102], [164, 805]),
                    ("drag", [164, 1102], [164, 805]),
                ]
                assert calls[-2:] == [("click", [165, 1216], 1), ("click", [1172, 909], 1)]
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
        metadata = {"screen_id": "lobby_page", "window_rect": [100, 200, 1200, 900], "image_path": str(image_path)}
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


def test_store_page_runner_logout_ignores_agent_settings_gear_point() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "garage.png"
        Image.new("RGB", (1200, 900), (25, 28, 30)).save(image_path)
        metadata = {"screen_id": "lobby_page", "window_rect": [100, 200, 1200, 900], "image_path": str(image_path)}
        decision = {
            "screen_id": "lobby_page",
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
            {"screen_id": "lobby_page", "window_rect": [100, 200, 1300, 1100], "image_path": str(image_path)},
            execute=False,
        )

    assert report.ok is True
    assert report.purchase_plan["logout_return_back_clicks"] == 0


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
                    "screen_id": "payment_page",
                    "reason": "hard-stop reached; close Steam overlay before standard logout",
                },
            },
            {"screen_id": "unknown", "window_rect": [631, 216, 1298, 1007], "image_path": str(image_path)},
            execute=False,
        )

    assert report.ok is True
    assert report.screen_id == "payment_page"
    assert report.relative_point == [649, 504]
    assert report.purchase_plan["logout_stage"] == "cancel_steam_transaction_then_game_logout"
    assert report.purchase_plan["logout_input_method"] == "escape_key_then_cancel_button"
    assert report.purchase_plan["logout_sequence"]["payment_overlay_close"] == [649, 504]
    assert report.purchase_plan["logout_return_back_clicks"] == 0
    assert report.purchase_plan["post_steam_close_logout_delay_seconds"] == 5.0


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
                    "screen_id": "payment_page",
                    "reason": "cancel transaction modal is visible",
                },
            },
            {
                "screen_id": "unknown",
                "ocr_text": "取消交易 您确定要取消这次交易吗？ 取消交易 继续交易",
                "window_rect": [499, 156, 2074, 1607],
                "image_path": str(image_path),
            },
            execute=False,
        )

    assert report.ok is True
    assert report.screen_id == "payment_page"
    assert report.relative_point == [780, 803]
    assert report.purchase_plan["logout_stage"] == "cancel_steam_transaction_confirm_then_game_logout"
    assert report.purchase_plan["logout_input_method"] == "mouse_click"
    assert report.purchase_plan["logout_sequence"]["payment_overlay_close"] == [780, 803]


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
            "screen_id": "unknown",
            "ocr_text": "取消交易 您确定要取消这次交易吗？ 取消交易 继续交易",
            "window_rect": [499, 156, 2074, 1607],
            "image_path": str(image_path),
        }
        captures = [
            {"screen_id": "payment_page", "window_rect": [499, 156, 2074, 1607], "image_path": str(image_path)},
            {"screen_id": "unknown", "window_rect": [499, 156, 2074, 1607], "image_path": str(garage_path)},
        ]
        calls: list[tuple[str, object]] = []
        original_focus_window = runner.focus_window
        original_click_point_repeated = runner.click_point_repeated
        original_capture_current_page_like = runner.capture_current_page_like
        original_execute_game_logout_sequence = runner.execute_game_logout_sequence
        original_sleep = runner.time.sleep
        try:
            runner.focus_window = lambda _title: None
            runner.click_point_repeated = lambda point, count, hwnd=None: calls.append(("click", point))
            runner.capture_current_page_like = lambda _metadata: captures.pop(0)
            runner.execute_game_logout_sequence = lambda next_metadata, decision, hwnd=None, **kwargs: calls.append(("game_logout", next_metadata.get("screen_id"), kwargs.get("force_initial_back")))
            runner.time.sleep = lambda _seconds: None
            report = runner.build_store_page_action(
                {"target_product_name": "强化器战令", "max_usd_price": "19.99"},
                {
                    "action": "logout_account",
                    "agent_decision": {
                        "screen_id": "payment_page",
                        "reason": "cancel transaction modal is visible",
                    },
                },
                metadata,
                execute=True,
            )
        finally:
            runner.focus_window = original_focus_window
            runner.click_point_repeated = original_click_point_repeated
            runner.capture_current_page_like = original_capture_current_page_like
            runner.execute_game_logout_sequence = original_execute_game_logout_sequence
            runner.time.sleep = original_sleep

    assert report.ok is True
    assert ("click", [1406, 1083]) in calls
    assert calls[-1] == ("game_logout", "unknown", True)


def test_store_page_runner_forced_logout_back_precedes_left_rail_scroll() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "ambiguous_lobby.png"
        Image.new("RGB", (1200, 900), (25, 28, 30)).save(image_path)
        metadata = {"screen_id": "lobby_page", "window_rect": [100, 200, 1200, 900], "image_path": str(image_path)}
        calls: list[tuple[str, list[int], int | None]] = []
        original_garage_home_visible = runner.garage_home_visible
        original_capture_current_page_like = runner.capture_current_page_like
        original_drag_point = runner.drag_point
        original_click_point_repeated = runner.click_point_repeated
        original_sleep = runner.time.sleep
        try:
            runner.garage_home_visible = lambda _metadata: True
            runner.capture_current_page_like = lambda _metadata: metadata
            runner.drag_point = lambda start, end, hwnd=None, **_kwargs: calls.append(("drag", start, end))
            runner.click_point_repeated = lambda point, count, hwnd=None: calls.append(("click", point, count))
            runner.time.sleep = lambda _seconds: None
            runner.execute_game_logout_sequence(metadata, {}, hwnd=None, force_initial_back=True)
        finally:
            runner.garage_home_visible = original_garage_home_visible
            runner.capture_current_page_like = original_capture_current_page_like
            runner.drag_point = original_drag_point
            runner.click_point_repeated = original_click_point_repeated
            runner.time.sleep = original_sleep

    assert calls[0] == ("click", [155, 276], 1)
    assert calls[1:3] == [("drag", [159, 938], [159, 695]), ("drag", [159, 938], [159, 695])]
    assert calls[3:] == [("click", [160, 1031], 1), ("click", [1090, 780], 1)]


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
            "screen_id": "lobby_page",
            "screen_inference": {"method": "window_capture_fallback"},
            "window_rect": [100, 200, 1200, 900],
            "image_path": str(image_path),
        }
        calls: list[tuple[str, list[int], int | None]] = []
        original_focus_window = runner.focus_window
        original_garage_home_visible = runner.garage_home_visible
        original_capture_current_page_like = runner.capture_current_page_like
        original_drag_point = runner.drag_point
        original_click_point_repeated = runner.click_point_repeated
        original_sleep = runner.time.sleep
        try:
            runner.focus_window = lambda _title: None
            runner.garage_home_visible = lambda _metadata: True
            runner.capture_current_page_like = lambda _metadata: metadata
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
            runner.garage_home_visible = original_garage_home_visible
            runner.capture_current_page_like = original_capture_current_page_like
            runner.drag_point = original_drag_point
            runner.click_point_repeated = original_click_point_repeated
            runner.time.sleep = original_sleep

    assert report.ok is True
    assert calls[0] == ("click", [155, 276], 1)
    assert calls[1:3] == [("drag", [159, 938], [159, 695]), ("drag", [159, 938], [159, 695])]
    assert calls[3:] == [("click", [160, 1031], 1), ("click", [1090, 780], 1)]


def test_store_page_runner_forced_logout_still_scrolls_when_garage_detection_is_weak() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "weak_garage.png"
        Image.new("RGB", (1200, 900), (25, 28, 30)).save(image_path)
        metadata = {"screen_id": "lobby_page", "window_rect": [100, 200, 1200, 900], "image_path": str(image_path)}
        calls: list[tuple[str, list[int], int | None]] = []
        original_garage_home_visible = runner.garage_home_visible
        original_capture_current_page_like = runner.capture_current_page_like
        original_drag_point = runner.drag_point
        original_click_point_repeated = runner.click_point_repeated
        original_sleep = runner.time.sleep
        try:
            runner.garage_home_visible = lambda _metadata: False
            runner.capture_current_page_like = lambda _metadata: metadata
            runner.drag_point = lambda start, end, hwnd=None, **_kwargs: calls.append(("drag", start, end))
            runner.click_point_repeated = lambda point, count, hwnd=None: calls.append(("click", point, count))
            runner.time.sleep = lambda _seconds: None
            runner.execute_game_logout_sequence(metadata, {}, hwnd=None, force_initial_back=True)
        finally:
            runner.garage_home_visible = original_garage_home_visible
            runner.capture_current_page_like = original_capture_current_page_like
            runner.drag_point = original_drag_point
            runner.click_point_repeated = original_click_point_repeated
            runner.time.sleep = original_sleep

    assert calls[:4] == [
        ("click", [155, 276], 1),
        ("drag", [159, 938], [159, 695]),
        ("drag", [159, 938], [159, 695]),
        ("click", [160, 1031], 1),
    ]
    assert calls[4:] == [("click", [1090, 780], 1)]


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
            "screen_id": "lobby_page",
            "screen_inference": {"method": "window_capture_fallback"},
            "window_rect": [100, 200, 1200, 900],
            "image_path": str(image_path),
        }
        original_garage_home_visible = runner.garage_home_visible
        try:
            runner.garage_home_visible = lambda _metadata: False
            report = runner.build_store_page_action(
                {"target_product_name": "SPHT集装箱 x5", "max_usd_price": "19.99"},
                {"action": "logout_account", "reason": "post-purchase logout"},
                metadata,
                execute=False,
            )
        finally:
            runner.garage_home_visible = original_garage_home_visible

    assert report.ok is True
    assert report.purchase_plan["logout_return_back_clicks"] == 2
    assert report.purchase_plan["logout_min_back_clicks"] == 2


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
    sys.modules["win32api"] = fake_win32api
    sys.modules["win32con"] = fake_win32con
    sys.modules["win32gui"] = fake_win32gui
    runner.platform.system = lambda: "Windows"
    try:
        runner.scroll_window([100, 200], -3600, hwnd=42)
    finally:
        runner.platform.system = original_platform_system
        for name, original in (("win32api", original_win32api), ("win32con", original_win32con), ("win32gui", original_win32gui)):
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original

    assert calls == [("foreground", 42), ("cursor", (100, 200)), ("wheel", (2048, -3600))]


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
                    "screen_id": "payment_page",
                    "reason": "Steam authorization boundary must close overlay before logout",
                },
            },
            {"screen_id": "shop_page", "window_rect": [631, 216, 1298, 1007], "image_path": str(image_path)},
            execute=False,
    )

    assert report.ok is True
    assert report.relative_point == [649, 504]
    assert report.purchase_plan["logout_stage"] == "cancel_steam_transaction_then_game_logout"
    assert report.purchase_plan["logout_input_method"] == "escape_key_then_cancel_button"
    assert report.purchase_plan["logout_sequence"]["payment_overlay_close"] == [649, 504]
    assert report.purchase_plan["logout_return_back_clicks"] == 0
    assert report.purchase_plan["post_steam_close_logout_delay_seconds"] == 5.0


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

        metadata = runner.infer_screen_id({
            "screen_id": "unknown",
            "image_path": str(image_path),
            "window_rect": [631, 216, 1298, 1007],
        })
    assert metadata["screen_id"] == "payment_page"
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

        metadata = runner.infer_screen_id({
            "screen_id": "unknown",
            "image_path": str(image_path),
            "window_rect": [631, 216, 1298, 1007],
        })
    assert metadata["screen_id"] == "payment_page"
    assert metadata["screen_inference"]["method"] == "visual_steam_checkout_frame"


def test_store_page_runner_selects_agent_verified_usd_product() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
        {
            "action": "select_product",
            "target_product_name": "进阶战令",
            "agent_decision": {
                "screen_id": "shop_page",
                "product_name": "进阶战令",
                "price_text": "$6.99",
                "relative_point": [640, 520],
            },
        },
        {"screen_id": "shop_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert report.ok is True
    assert report.relative_point == [640, 520]
    assert report.absolute_point == [740, 720]


def test_store_page_runner_clicks_product_buy_with_agent_decision() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
        {
            "action": "click_product_buy",
            "target_product_name": "进阶战令",
            "agent_decision": {
                "screen_id": "product_detail_page",
                "product_name": "进阶战令",
                "price_text": "$6.99",
                "relative_point": [1485, 1195],
            },
        },
        {"screen_id": "product_detail_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert report.ok is True
    assert report.relative_point == [1485, 1195]
    assert report.absolute_point == [1585, 1395]
    assert report.requires_post_action_screenshot is True
    assert report.purchase_plan["post_buy_payment_reveal"]["wheel_delta"] == -360
    assert report.purchase_plan["post_buy_payment_reveal"]["delay_seconds"] == 2.0
    assert report.purchase_plan["post_buy_payment_reveal"]["execution_owner"] == "runner_same_operation"


def test_store_page_runner_qqma_buy_overrides_weak_lobby_screen_guess() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "占卜机 x7", "max_usd_price": "10.99"},
        {
            "action": "click_product_buy",
            "target_product_name": "占卜机 x7",
            "agent_decision": {
                "screen_id": "unknown",
                "product_name": "占卜机 x7",
                "variant_label": "占卜机 x7",
                "price_text": "$10.99",
                "relative_point": [945, 1180],
                "reason": "QQMA sees the exact x7 detail option and USD price",
            },
        },
        {
            "screen_id": "lobby_page",
            "screen_inference": {"method": "window_capture_fallback", "confidence": 0.35},
            "window_rect": [499, 156, 2074, 1607],
        },
        execute=False,
    )
    assert report.ok is True
    assert report.relative_point == [945, 1180]
    assert report.purchase_plan["next_command"] == "click_product_buy"
    assert report.purchase_plan["agent_decision_override"]["product_name"] == "占卜机 x7"


def test_store_page_runner_snaps_product_buy_to_detected_green_button() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260608T052341Z.png"
    if not image_path.exists():
        return

    report = runner.build_store_page_action(
        {"target_product_name": "250金币", "max_usd_price": "0.99"},
        {
            "action": "click_product_buy",
            "target_product_name": "250金币",
            "agent_decision": {
                "screen_id": "product_detail_page",
                "product_name": "250金币",
                "variant_label": "250金币",
                "price_text": "$0.99",
                "relative_point": [1064, 917],
            },
        },
        {
            "screen_id": "unknown",
            "image_path": str(image_path),
            "window_rect": [631, 216, 1298, 1007],
        },
        execute=False,
    )

    assert report.ok is True
    assert report.screen_id == "product_detail_page"
    assert report.relative_point == [1000, 872]
    assert report.absolute_point == [1631, 1088]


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
        {"screen_id": "product_detail_page", "ocr_words": words},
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
            {"screen_id": "product_detail_page", "ocr_words": words, "image_path": str(image_path)},
        )
    assert candidate is not None
    assert candidate["variant_label"] == "x1"
    assert candidate["price_text"] == "$4.99"
    assert candidate["relative_center"] == [692, 853]


def test_store_page_runner_selects_generic_detail_variant_command() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "超级惊喜 x5", "expected_usd_price": "24.99", "max_usd_price": "24.99"},
        {
            "action": "select_product_variant",
            "target_product_name": "超级惊喜 x5",
            "agent_decision": {
                "screen_id": "product_detail_page",
                "product_name": "超级惊喜 x5",
                "variant_label": "x5",
                "price_text": "$24.99",
                "relative_point": [738, 801],
            },
        },
        {"screen_id": "product_detail_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert report.ok is True
    assert report.action == "select_product_variant"
    assert report.relative_point == [738, 801]
    assert report.requires_post_action_screenshot is True
    assert report.purchase_plan["post_variant_payment_reveal"]["execution_owner"] == "runner_same_operation"


def test_store_page_runner_accepts_detail_variant_label_with_quantity_and_price() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "“超赞！”集装箱 x10", "expected_usd_price": "69.99", "max_usd_price": "69.99"},
        {
            "action": "select_product_variant",
            "target_product_name": "“超赞！”集装箱 x10",
            "agent_decision": {
                "screen_id": "product_detail_page",
                "variant_label": "x10 / $69.99",
                "price_text": "$69.99",
                "relative_point": [684, 883],
            },
        },
        {"screen_id": "product_detail_page", "window_rect": [631, 216, 1298, 1007]},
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
            runner.capture_current_page_like = lambda _metadata: {
                "screen_id": "payment_page",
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
                        "screen_id": "product_detail_page",
                        "product_name": "超级惊喜 x5",
                        "variant_label": "x5",
                        "price_text": "$24.99",
                        "relative_point": [738, 801],
                    },
                },
                {"screen_id": "product_detail_page", "window_rect": [100, 200, 1200, 900]},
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
    assert calls == [("click", [838, 1001], 1), ("scroll", [700, 650], -360)]
    assert report.purchase_plan["post_variant_payment_reveal"]["executed"] is True
    assert report.purchase_plan["post_variant_payment_reveal"]["screen_id"] == "payment_page"
    assert report.purchase_plan["post_variant_payment_reveal"]["post_action_observe_delay_seconds"] == 2.0
    assert sleep_calls[-2:] == [2.0, 2.0]


def test_store_page_runner_prefers_stable_product_detail_over_loading_frame() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    metadata_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260708T150658Z.json"
    if not metadata_path.exists():
        return
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    enriched = runner.enrich_metadata_with_ocr(metadata, target_product_name="扩展战令（Sierra Picada）")
    inferred = runner.infer_screen_id(enriched)
    assert runner.metadata_has_usd_price_marker(enriched) is True
    assert inferred["screen_id"] == "product_detail_page"


def test_store_page_runner_confirm_accepts_matched_payment_fields() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {
            "target_product_name": "占卜机 x7",
            "expected_usd_price": "10.99",
            "max_usd_price": "10.99",
            "payment_confirmation": {"confirmed": True},
            "order_authorization": {"authorized": True},
            "final_purchase_execution": {"authorized": True, "mode": "live", "skip_click_execution": True},
        },
        {
            "action": "confirm_payment",
            "target_product_name": "占卜机 x7",
            "agent_decision": {
                "screen_id": "payment_page",
                "matched_product_name": "占卜机 x7",
                "matched_price_usd": 10.99,
                "authorize_button_visible": True,
                "relative_point": [1004, 744],
            },
        },
        {"screen_id": "payment_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )

    assert report.ok is True
    assert report.purchase_plan["next_command"] == "confirm_payment"
    assert report.purchase_plan["authorization_channel"] == "live_final_purchase_execution"
    assert report.purchase_plan["skip_click_execution"] is True


def test_store_page_runner_payment_close_logout_uses_two_back_clicks() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "shop.png"
        Image.new("RGB", (1200, 900), (25, 28, 30)).save(image_path)
        metadata = {"screen_id": "shop_page", "window_rect": [100, 200, 1200, 900], "image_path": str(image_path)}
        calls: list[tuple[str, object, object]] = []
        original_garage_home_visible = runner.garage_home_visible
        original_drag_point = runner.drag_point
        original_click_point_repeated = runner.click_point_repeated
        original_sleep = runner.time.sleep
        try:
            runner.garage_home_visible = lambda _metadata: False
            runner.drag_point = lambda start, end, hwnd=None, **_kwargs: calls.append(("drag", start, end))
            runner.click_point_repeated = lambda point, count, hwnd=None: calls.append(("click", point, count))
            runner.time.sleep = lambda _seconds: None
            runner.execute_game_logout_sequence(metadata, {}, hwnd=None, force_initial_back=True, min_back_clicks=2)
        finally:
            runner.garage_home_visible = original_garage_home_visible
            runner.drag_point = original_drag_point
            runner.click_point_repeated = original_click_point_repeated
            runner.time.sleep = original_sleep

    assert calls[:2] == [("click", [155, 276], 1), ("click", [155, 276], 1)]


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
                    "screen_id": "product_detail_page",
                    "direction": "next",
                    "reason": "current detail page shows gold mode; switch to next purchase mode before buying",
                },
            },
            {"screen_id": "product_detail_page", "image_path": str(image_path), "window_rect": [100, 200, 1298, 1007]},
            execute=False,
        )
    assert report.ok is True
    assert report.action == "switch_purchase_page"
    assert report.relative_point == [593, 872]
    assert report.absolute_point == [693, 1072]
    assert report.purchase_plan["purchase_page_switch"]["direction"] == "next"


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
                        "screen_id": "product_detail_page",
                        "direction": "next",
                        "reason": "switch detail page after hover stabilization",
                    },
                },
                {"screen_id": "product_detail_page", "image_path": str(image_path), "window_rect": [100, 200, 2074, 1607]},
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
    runner = load_repo_module("qq_agent_service/app/qqma_recharge_runner.py")
    ok, blockers, normalized = runner.validate_runner_command(
        {
            "schema_version": "qqma_runner_command_v1",
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "action": "switch_purchase_page",
            "reason": "switch detail page to USD purchase mode",
            "target_product_name": "X Kampfpanzer 50 t",
            "agent_decision": {"screen_id": "product_detail_page", "direction": "next", "relative_point": [593, 898]},
        },
        {"task_id": "qqma-recharge-ARMTEST", "source_order_id": "ARMTEST", "target_product_name": "X Kampfpanzer 50 t"},
    )
    assert ok is True
    assert blockers == []
    assert normalized["action"] == "switch_purchase_page"


def test_qqma_runner_does_not_require_qqma_geometry_for_continue_to_shop_macro() -> None:
    runner = load_repo_module("qq_agent_service/app/qqma_recharge_runner.py")
    ok, blockers, normalized = runner.validate_runner_command(
        {
            "schema_version": "qqma_runner_command_v1",
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "action": "continue_to_shop",
            "reason": "runner-owned macro opens shop from lobby",
            "agent_decision": {"screen_id": "lobby_page"},
        },
        {"task_id": "qqma-recharge-ARMTEST", "source_order_id": "ARMTEST", "target_product_name": "进阶战令"},
    )
    assert ok is True
    assert blockers == []
    assert normalized["action"] == "continue_to_shop"


def test_store_page_runner_refuses_wrong_price_generic_detail_variant_command() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "超级惊喜 x5", "expected_usd_price": "24.99", "max_usd_price": "24.99"},
        {
            "action": "select_product_variant",
            "target_product_name": "超级惊喜 x5",
            "agent_decision": {
                "screen_id": "product_detail_page",
                "product_name": "超级惊喜 x5",
                "variant_label": "x10",
                "price_text": "$44.99",
                "relative_point": [738, 801],
            },
        },
        {"screen_id": "product_detail_page", "window_rect": [100, 200, 1200, 900]},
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
            "screen_id": "product_detail_page",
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
                "screen_id": "product_detail_page",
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
                "screen_id": "product_detail_page",
                "image_path": str(image_path),
                "ocr_words": [
                    {"text": "$9.99", "left": 915, "top": 685, "width": 80, "height": 28, "confidence": 90},
                    {"text": "剩余", "left": 858, "top": 618, "width": 60, "height": 28, "confidence": 80},
                    {"text": "0", "left": 925, "top": 618, "width": 18, "height": 28, "confidence": 80},
                ],
            },
        )

    assert marker is None


def test_store_page_runner_blocks_wrong_lucky_tier_buy_decision() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "幸运V级", "max_usd_price": "6.99"},
        {
            "action": "click_product_buy",
            "target_product_name": "幸运V级",
            "agent_decision": {
                "screen_id": "product_detail_page",
                "product_name": "幸运VI级",
                "variant_label": "幸运VI级",
                "price_text": "$6.99",
                "relative_point": [1485, 1195],
            },
        },
        {"screen_id": "product_detail_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert report.ok is False
    assert "agent decision product_name does not match command target_product_name" in report.blockers
    assert "agent decision variant_label does not match command target_product_name" in report.blockers


def test_store_page_runner_allows_exact_lucky_tier_buy_decision() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "幸运V级", "max_usd_price": "6.99"},
        {
            "action": "click_product_buy",
            "target_product_name": "幸运V级",
            "agent_decision": {
                "screen_id": "product_detail_page",
                "product_name": "幸运V级",
                "variant_label": "幸运V级",
                "price_text": "$6.99",
                "relative_point": [1485, 1195],
            },
        },
        {"screen_id": "product_detail_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert report.ok is True
    assert report.relative_point == [1485, 1195]


def test_store_page_runner_selects_gold_target_card_only_for_variant_inspection() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "X Kampfpanzer", "max_usd_price": "34.99"},
        {
            "action": "select_product",
            "target_product_name": "X Kampfpanzer",
            "agent_decision": {
                "screen_id": "shop_page",
                "product_name": "X Kampfpanzer 50 t",
                "price_text": "16 500 金币",
                "purchase_page_marker": "1/2",
                "relative_point": [520, 760],
            },
        },
        {"screen_id": "shop_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert report.ok is True
    assert report.purchase_plan["next_command"] == "select_product"
    assert report.purchase_plan["qqma_image_selection"]["owner"] == "QQMA image recognition"
    assert report.purchase_plan["qqma_image_selection"]["requires_later_price_verification"] is True
    assert report.relative_point == [520, 760]


def test_store_page_runner_allows_agent_product_name_select_before_price() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "陌生人小队", "max_usd_price": "34.99"},
        {
            "action": "select_product",
            "target_product_name": "陌生人小队",
            "agent_decision": {
                "screen_id": "shop_page",
                "product_name": "陌生人小队",
                "relative_point": [613, 791],
            },
        },
        {
            "screen_id": "shop_page",
            "window_rect": [100, 200, 1200, 900],
        },
        execute=False,
    )
    assert report.ok is True
    assert report.purchase_plan["next_command"] == "select_product"
    assert report.purchase_plan["qqma_image_selection"]["owner"] == "QQMA image recognition"
    assert report.purchase_plan["qqma_image_selection"]["requires_later_price_verification"] is True
    assert report.relative_point == [613, 791]


def test_store_page_runner_refuses_local_matched_candidate_point_for_select_product() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "进阶战令（Sierra Picada）", "max_usd_price": "6.99"},
        {
            "action": "select_product",
            "target_product_name": "进阶战令（Sierra Picada）",
            "agent_decision": {
                "screen_id": "shop_page",
                "reason": "QQMA must provide product click geometry",
            },
        },
        {
            "screen_id": "shop_page",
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
    assert "runner_local_matched_point" not in report.purchase_plan


def test_store_page_runner_classifies_visible_shop_before_loading_fallback() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260706T065439Z.png"
    if not image_path.exists():
        return

    metadata = runner.infer_screen_id(
        runner.enrich_metadata_with_ocr(
            {
                "screen_id": "unknown",
                "image_path": str(image_path),
                "window_rect": [0, 0, 1298, 1007],
            }
        )
    )

    assert metadata["screen_id"] == "shop_page"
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
                    "screen_id": "shop_page",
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
                    "screen_id": "shop_page",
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


def test_strict_sku_validation_runner_declares_full_login_order() -> None:
    runner = load_script("qqma_recharge_strict_sku_validation.py")
    assert runner.strict_required_step_names() == (
        "start_autonomous_login_runner",
        "submit_qqma_runner_loop",
        "qqma_tool_loop_terminal",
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

    assert validator.shop_category_candidates(product) == ["discount", "container"]
    assert validator.product_tag(product) == "discount,container"


def test_strict_sku_validation_submits_single_runner_loop_request() -> None:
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

    def fake_submit(dispatch: dict, *, operator_user_id: str, runner_info: dict | None = None) -> dict:
        captured["dispatch"] = dispatch
        captured["operator_user_id"] = operator_user_id
        captured["runner_info"] = runner_info
        return {"submitted": True, "session_key": "agent:qqmanageragent:recharge:TEST"}

    def fake_start_runner(dispatch: dict, *, operator_user_id: str, wait_launch_seconds: int = 90) -> dict:
        captured["runner_dispatch"] = dispatch
        captured["runner_operator_user_id"] = operator_user_id
        return {"started": True, "pid": 12345, "mode": "autonomous_login_bootstrap"}

    original_submit = runner.qqma_recharge_dispatcher.submit_recharge_dispatch
    original_start_runner = runner.qqma_recharge_runner_launcher.start_autonomous_login_runner
    original_wait = validator.wait_for_qqma_tool_loop
    runner.qqma_recharge_dispatcher.submit_recharge_dispatch = fake_submit
    runner.qqma_recharge_runner_launcher.start_autonomous_login_runner = fake_start_runner
    validator.wait_for_qqma_tool_loop = lambda _dispatch, _steps: "authorization_click_skipped_no_purchase"  # type: ignore[method-assign]

    steps: list[dict] = []
    try:
        status = validator.submit_qqma_runner_loop(
            {"source_order_id": "TEST", "task_id": "qqma-recharge-TEST", "operator_user_id": 1, "shop_category_candidates": ["discount", "container"]},
            steps,
        )
    finally:
        runner.qqma_recharge_dispatcher.submit_recharge_dispatch = original_submit
        runner.qqma_recharge_runner_launcher.start_autonomous_login_runner = original_start_runner
        validator.wait_for_qqma_tool_loop = original_wait

    assert status == "authorization_click_skipped_no_purchase"
    assert steps[0]["name"] == "start_autonomous_login_runner"
    assert steps[0]["status"] == "started"
    assert steps[1]["name"] == "submit_qqma_runner_loop"
    assert steps[1]["status"] == "submitted"
    assert captured["operator_user_id"] == 1
    assert captured["runner_operator_user_id"] == 1
    assert captured["runner_info"] == {"started": True, "pid": 12345, "mode": "autonomous_login_bootstrap"}
    assert "qqma_product_selection_only" not in (captured["dispatch"] or {})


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
        original_root = runner.REPO_ROOT
        runner.REPO_ROOT = root
        run_root = root / "artifacts" / "qqma_recharge_runs"
        run_root.mkdir(parents=True)
        (run_root / "qqma-recharge-ARMVALTERMINAL_runner_status.json").write_text(
            json.dumps({"status": "login_failed_credentials_requested"}),
            encoding="utf-8",
        )
        try:
            status = runner.terminal_report_status(dispatch)
        finally:
            runner.REPO_ROOT = original_root

    assert status == "login_failed_credentials_requested"


def test_strict_sku_validation_no_longer_owns_screen_step_candidates() -> None:
    runner = load_script("qqma_recharge_strict_sku_validation.py")
    candidates = runner.strict_step_screen_candidates()

    assert candidates == {}


def test_strict_sku_validation_qqma_loop_does_not_emit_watchdog_runs() -> None:
    source = (ROOT / "scripts" / "qqma_recharge_strict_sku_validation.py").read_text(encoding="utf-8")
    loop_body = source.split("    def wait_for_qqma_tool_loop", 1)[1].split("    def append_report", 1)[0]

    assert "terminal_report_status" in loop_body
    assert "submit_recharge_watchdog_poke" not in loop_body
    assert "qqma_tool_loop_watchdog_poke" not in loop_body
    assert "submit_product_selection_request" not in source


def test_strict_sku_validation_prefers_payment_and_logout_markers_over_late_abort() -> None:
    runner = load_script("qqma_recharge_strict_sku_validation.py")
    dispatch = {"task_id": "qqma-recharge-STRICTMARKER"}
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        original_root = runner.REPO_ROOT
        runner.REPO_ROOT = root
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
            runner.REPO_ROOT = original_root

    assert status == "authorization_click_skipped_no_purchase"


def test_store_page_runner_rejects_out_of_bounds_shop_cart_region() -> None:
    from PIL import Image

    runner = load_script("steam_wotb_store_page_runner.py")
    with tempfile.TemporaryDirectory() as td:
        image_path = Path(td) / "shop_cart_region_bounds.png"
        Image.new("RGB", (667, 791), (25, 28, 30)).save(image_path)
        metadata = {"image_path": str(image_path)}
        assert runner.top_right_shop_cart_entry_region(metadata, [1145, 70]) is False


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


def test_store_page_runner_refuses_gold_target_card_as_buy_button() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "X Kampfpanzer", "max_usd_price": "34.99"},
        {
            "action": "click_product_buy",
            "target_product_name": "X Kampfpanzer",
            "agent_decision": {
                "screen_id": "product_detail_page",
                "product_name": "X Kampfpanzer 50 t",
                "price_text": "16 500 金币",
                "purchase_page_marker": "1/2",
                "relative_point": [1485, 1195],
            },
        },
        {"screen_id": "product_detail_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert report.ok is False
    assert any("planner did not verify product buy target" in blocker for blocker in report.blockers)


def test_store_page_runner_allows_agent_target_match_select_before_structured_price() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "周年庆强化器战令", "max_usd_price": "19.99"},
        {
            "action": "select_product",
            "agent_decision": {
                "screen_id": "shop_page",
                "product_name": "强化器战令",
                "relative_point": [1010, 1160],
            },
        },
        {
            "screen_id": "shop_page",
            "window_rect": [100, 200, 1200, 900],
        },
        execute=False,
    )
    assert report.ok is True
    assert report.relative_point == [1010, 1160]
    assert report.purchase_plan["next_command"] == "select_product"
    assert report.purchase_plan["qqma_image_selection"]["requires_later_price_verification"] is True


def test_store_page_runner_prefers_same_title_usd_card_over_non_usd_card() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    metadata = {
        "screen_id": "shop_page",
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
                "screen_id": "shop_page",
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
        "screen_id": "shop_page",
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
                "screen_id": "shop_page",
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
                "screen_id": "shop_page",
                "product_name": "金币补给",
                "price_text": "$9.99",
                "relative_point": [640, 520],
            },
        },
        {
            "screen_id": "shop_page",
            "window_rect": [100, 200, 1200, 900],
        },
        execute=False,
    )
    assert report.ok is False
    assert "agent decision product_name does not match command target_product_name" in report.blockers


def test_store_page_runner_skips_final_authorization_in_live_channel_when_requested() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {
            "target_product_name": "进阶战令",
            "max_usd_price": "6.99",
            "payment_confirmation": {"confirmed": True},
            "order_authorization": {"authorized": True},
            "final_purchase_execution": {"authorized": True, "mode": "live", "skip_click_execution": True},
        },
        {
            "action": "confirm_payment",
            "target_product_name": "进阶战令",
            "agent_decision": {
                "screen_id": "payment_page",
                "product_name": "进阶战令",
                "price_text": "$6.99",
                "relative_point": [840, 760],
            },
        },
        {"screen_id": "payment_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert report.ok is True
    assert report.executed is False
    assert report.purchase_plan["next_command"] == "confirm_payment"
    assert report.purchase_plan["authorization_channel"] == "live_final_purchase_execution"
    assert report.purchase_plan["skip_click_execution"] is True
    assert report.marker_report == {"skip_click_execution": True}
    assert report.blockers == []


def test_login_worker_blocks_finalize_without_executed_payment_marker() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {
            "event": root / "task_runner_event.json",
            "command": root / "task_qqma_command.json",
        }
        worker._logout_marker_path(paths).write_text(
            json.dumps(
                {
                    "status": "store_page_action_executed",
                    "action": "logout_account",
                    "verified_logout": True,
                }
            ),
            encoding="utf-8",
        )
        result = worker._execute_command(
            {"source_order_id": "ARMTEST", "operator_user_id": "534612161"},
            paths,
            {
                "schema_version": "qqma_runner_command_v1",
                "task_id": "qqma-recharge-ARMTEST",
                "source_order_id": "ARMTEST",
                "action": "finalize_purchase_success",
                "reason": "should not complete without executed payment marker",
                "purchase_success_evidence": {"summary": "QQMA wrote confirm_payment but runner blocked it"},
            },
        )

    assert result["status"] == "purchase_completion_blocked_without_payment_execution"
    assert result["required_next_action"] == "advance_runner"


def test_login_worker_payment_authorization_marker_requires_executed_confirm() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {"event": root / "task_runner_event.json"}
        assert worker._payment_authorization_completed(paths) is False
        worker._write_payment_authorization_marker(
            paths,
            {"status": "store_page_action_executed", "action": "confirm_payment"},
            {
                "executed": False,
                "purchase_plan": {"next_command": "logout_account"},
                "screenshot_path": "steam_checkout.png",
            },
        )
        assert worker._payment_authorization_completed(paths) is False
        assert worker._payment_authorization_click_skipped(paths) is False
        worker._write_payment_authorization_marker(
            paths,
            {"status": "store_page_action_executed", "action": "confirm_payment"},
            {
                "executed": False,
                "purchase_plan": {
                    "next_command": "confirm_payment",
                    "authorization_channel": "live_final_purchase_execution",
                    "skip_click_execution": True,
                },
                "screenshot_path": "steam_checkout.png",
            },
        )
        assert worker._payment_authorization_completed(paths) is False
        assert worker._payment_authorization_click_skipped(paths) is True
        worker._write_payment_authorization_marker(
            paths,
            {"status": "store_page_action_executed", "action": "confirm_payment"},
            {
                "executed": True,
                "purchase_plan": {"next_command": "confirm_payment"},
                "screenshot_path": "steam_checkout.png",
            },
        )
        assert worker._payment_authorization_completed(paths) is True
        assert worker._payment_authorization_click_skipped(paths) is False


def test_login_worker_finalize_skipped_authorization_does_not_complete_order() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
    cancelled: list[tuple[str, str, str]] = []
    original_cancel_order = worker.arsenal_orders.cancel_order
    original_notify_masters = worker._notify_masters
    worker.arsenal_orders.cancel_order = lambda order_id, operator_user_id, note="": cancelled.append((order_id, operator_user_id, note)) or {"order_id": order_id, "status": "cancelled"}
    worker._notify_masters = lambda *args, **kwargs: [{"ok": True}]
    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            paths = {
                "event": root / "task_runner_event.json",
                "command": root / "task_qqma_command.json",
            }
            worker._logout_marker_path(paths).write_text(
                json.dumps(
                    {
                        "status": "store_page_action_executed",
                        "action": "logout_account",
                        "verified_logout": True,
                    }
                ),
                encoding="utf-8",
            )
            worker._write_payment_authorization_marker(
                paths,
                {"status": "store_page_action_executed", "action": "confirm_payment"},
                {
                    "executed": False,
                    "purchase_plan": {
                        "authorization_channel": "live_final_purchase_execution",
                        "skip_click_execution": True,
                    },
                    "screenshot_path": "steam_checkout.png",
                },
            )
            result = worker._execute_command(
                {
                    "source_order_id": "ARMTEST",
                    "operator_user_id": "534612161",
                    "target_product_name": "进阶战令",
                    "expected_usd_price": "6.99",
                },
                paths,
                {
                    "schema_version": "qqma_runner_command_v1",
                    "task_id": "qqma-recharge-ARMTEST",
                    "source_order_id": "ARMTEST",
                    "action": "finalize_purchase_success",
                    "reason": "authorization page verified with skip_click_execution",
                    "purchase_success_evidence": {"summary": "QQMA verified Steam authorization page"},
                },
            )
    finally:
        worker.arsenal_orders.cancel_order = original_cancel_order
        worker._notify_masters = original_notify_masters

    assert result["status"] == "authorization_click_skipped_no_purchase"
    assert result["order_status"] == "cancelled"
    assert cancelled and cancelled[0][0] == "ARMTEST"
    assert "未发生真实购买" in cancelled[0][2]
    assert "skip_click_execution" in cancelled[0][2]


def test_login_worker_auto_finalizes_skip_click_after_verified_logout() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
    cancelled: list[tuple[str, str, str]] = []
    original_cancel_order = worker.arsenal_orders.cancel_order
    original_notify_masters = worker._notify_masters
    original_run_store_page_action = worker._run_windows_store_page_action
    original_run_capture = worker._run_windows_capture_current_page
    original_logout_capture_verified = worker._logout_capture_verified
    original_delay = worker.POST_ACTION_CAPTURE_DELAY_SECONDS
    worker.arsenal_orders.cancel_order = lambda order_id, operator_user_id, note="": cancelled.append((order_id, operator_user_id, note)) or {"order_id": order_id, "status": "cancelled"}
    worker._notify_masters = lambda *args, **kwargs: [{"ok": True}]
    worker._run_windows_store_page_action = lambda _paths, _command_path: SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "action": "logout_account", "executed": True}), stderr="")
    worker._run_windows_capture_current_page = lambda _paths: SimpleNamespace(returncode=0, stdout=json.dumps({"metadata_path": "/tmp/logout.json", "image_path": "/tmp/logout.png", "screen_id": "unknown"}), stderr="")
    worker._logout_capture_verified = lambda _result: True
    worker.POST_ACTION_CAPTURE_DELAY_SECONDS = 0
    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            paths = {
                "command": root / "command.json",
                "event": root / "runner_event.json",
                "purchase_plan": root / "purchase_plan.json",
            }
            worker._write_payment_authorization_marker(
                paths,
                {"status": "store_page_action_executed", "action": "confirm_payment"},
                {
                    "executed": False,
                    "purchase_plan": {
                        "authorization_channel": "live_final_purchase_execution",
                        "skip_click_execution": True,
                    },
                    "screenshot_path": "steam_checkout.png",
                },
            )
            result = worker._execute_command(
                {
                    "task_id": "qqma-recharge-ARMTEST",
                    "source_order_id": "ARMTEST",
                    "operator_user_id": "534612161",
                    "target_product_name": "占卜机 x7",
                    "expected_usd_price": "10.99",
                },
                paths,
                {
                    "schema_version": "qqma_runner_command_v1",
                    "task_id": "qqma-recharge-ARMTEST",
                    "source_order_id": "ARMTEST",
                    "action": "logout_account",
                    "reason": "logout after skip-click authorization marker",
                },
            )
    finally:
        worker.arsenal_orders.cancel_order = original_cancel_order
        worker._notify_masters = original_notify_masters
        worker._run_windows_store_page_action = original_run_store_page_action
        worker._run_windows_capture_current_page = original_run_capture
        worker._logout_capture_verified = original_logout_capture_verified
        worker.POST_ACTION_CAPTURE_DELAY_SECONDS = original_delay

    assert result["status"] == "authorization_click_skipped_no_purchase"
    assert result["auto_terminal_result"]["status"] == "authorization_click_skipped_no_purchase"
    assert cancelled and cancelled[0][0] == "ARMTEST"


def test_login_worker_payment_page_confirms_before_second_reveal_when_dual_signal_ready() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "SPHT集装箱 x10",
            "expected_usd_price": "49.99",
            "max_usd_price": "49.99",
        }
        paths = {
            "status": root / "status.json",
            "purchase_plan": root / "purchase_plan.json",
            "intervention_report": root / "intervention_report.json",
            "event": root / "event.json",
            "command_history": root / "history",
        }
        paths["status"].write_text(json.dumps({"status": "login_runner_ready"}), encoding="utf-8")
        state = {"payment_authorize_reveal_attempts": 1}
        metadata = {
            "screen_id": "payment_page",
            "image_path": "/tmp/steam_checkout.png",
            "metadata_path": "/tmp/steam_checkout.json",
        }
        last_result = {"action": "reveal_payment_authorize", "post_action_capture": {"screen_id": "payment_page"}}
        plan = {
            "ok": True,
            "screen_id": "payment_page",
            "next_command": "confirm_payment",
            "reason": "payment_page verified by product name and USD price; live final purchase execution authorized",
            "matched_candidate": {
                "product_name": "SPHT集装箱",
                "price_usd": 49.99,
                "relative_center": [1072, 756],
            },
        }

        original_latest_observation = worker._latest_observation
        original_load_observation_metadata = worker._load_observation_metadata
        original_load_store_page_runner = worker._load_store_page_runner
        original_current_purchase_plan = worker._current_purchase_plan
        original_write_current_purchase_plan = worker._write_current_purchase_plan
        try:
            worker._latest_observation = lambda _last_result: {"metadata_path": "/tmp/steam_checkout.json"}
            worker._load_observation_metadata = lambda _obs: dict(metadata)
            worker._load_store_page_runner = lambda: SimpleNamespace(
                infer_screen_id=lambda enriched: enriched,
                enrich_metadata_with_ocr=lambda observed, target_product_name="": observed,
            )
            worker._current_purchase_plan = lambda _dispatch, _metadata: dict(plan)
            worker._write_current_purchase_plan = lambda _paths, _metadata, _plan: None
            command = worker._build_autonomous_next_command(dispatch, paths, last_result, state)
        finally:
            worker._latest_observation = original_latest_observation
            worker._load_observation_metadata = original_load_observation_metadata
            worker._load_store_page_runner = original_load_store_page_runner
            worker._current_purchase_plan = original_current_purchase_plan
            worker._write_current_purchase_plan = original_write_current_purchase_plan

    assert command is not None
    assert command["action"] == "confirm_payment"
    assert command["agent_decision"]["screen_id"] == "payment_page"
    assert command["agent_decision"]["product_name"] == "SPHT集装箱"
    assert command["agent_decision"]["price_text"] == "$49.99 USD"
    assert state["payment_authorize_reveal_attempts"] == 1


def test_recharge_runner_command_contract_rejects_malformed_scroll_and_payment_unknown() -> None:
    runner = load_repo_module("qq_agent_service/app/qqma_recharge_runner.py")
    dispatch = {
        "task_id": "qqma-recharge-ARMTEST",
        "source_order_id": "ARMTEST",
        "target_product_name": "强化器战令",
    }

    ok, blockers, _ = runner.validate_runner_command(
        {
            "schema_version": "qqma_runner_command_v1",
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "action": "scroll_store",
            "reason": "malformed scroll",
            "agent_decision": {"screen_id": "shop_page", "relative_point": [100, 200]},
        },
        dispatch,
    )
    assert ok is False
    assert "agent_decision.wheel_delta is required for scroll_store" in blockers

    ok, blockers, _ = runner.validate_runner_command(
        {
            "schema_version": "qqma_runner_command_v1",
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "action": "confirm_payment",
            "reason": "unknown payment page",
            "target_product_name": "强化器战令",
            "agent_decision": {"screen_id": "unknown", "relative_point": [1400, 1033]},
        },
        dispatch,
    )
    assert ok is False
    assert "confirm_payment requires agent_decision.screen_id=payment_page" in blockers

    ok, blockers, _ = runner.validate_runner_command(
        {
            "schema_version": "qqma_runner_command_v1",
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "action": "scroll_store",
            "reason": "valid scroll",
            "agent_decision": {"screen_id": "shop_page", "relative_point": [100, 200], "wheel_delta": -2400},
        },
        dispatch,
    )
    assert ok is True
    assert blockers == []

    ok, blockers, _ = runner.validate_runner_command(
        {
            "schema_version": "qqma_runner_command_v1",
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "action": "select_product",
                "reason": "QQMA image decision must supply geometry",
                "target_product_name": "强化器战令",
                "agent_decision": {"screen_id": "shop_page"},
            },
            dispatch,
        )
    assert ok is False
    assert "agent_decision.relative_point or grid_json+grid_cell is required for select_product" in blockers
    assert "agent_decision.product_name or variant_label is required for select_product" in blockers


def test_qqma_recharge_tool_builds_dismiss_popup_safe_action_from_agent_point() -> None:
    tool = load_script("qqma_recharge_tool.py")
    runner = load_repo_module("qq_agent_service/app/qqma_recharge_runner.py")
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
    runner = load_repo_module("qq_agent_service/app/qqma_recharge_runner.py")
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
            json.dumps({"screen_id": "news_popup", "image_path": str(image_path), "window_rect": [100, 200, 1200, 900]}),
            encoding="utf-8",
        )

        command = tool._command_for(
            "dismiss_popup",
            {
                "reason": "screen_id macro closes news popup",
                "agent_decision": {"screen_id": "news_popup", "metadata_json": str(metadata_path)},
            },
            dispatch,
        )

        ok, blockers, normalized = runner.validate_runner_command(command, dispatch)

        assert ok, blockers
        assert normalized["safe_action"]["metadata_json"] == str(metadata_path)
        assert normalized["safe_action"]["relative_point"] == "58,86"
        assert Path(normalized["safe_action"]["grid_json"]).exists()
        assert tool._observed_next_tools("task_popup") == ["advance_runner"]


def test_qqma_recharge_tool_accepts_metadata_json_object_for_popup_macro() -> None:
    tool = load_script("qqma_recharge_tool.py")
    runner = load_repo_module("qq_agent_service/app/qqma_recharge_runner.py")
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
            json.dumps({"screen_id": "news_popup", "image_path": str(image_path), "window_rect": [100, 200, 1200, 900]}),
            encoding="utf-8",
        )

        command = tool._command_for(
            "dismiss_popup",
            {
                "reason": "screen_id macro closes news popup",
                "agent_decision": {"screen_id": "news_popup", "metadata_json": {"metadata_path": str(metadata_path)}},
            },
            dispatch,
        )

        ok, blockers, normalized = runner.validate_runner_command(command, dispatch)

        assert ok, blockers
        assert normalized["safe_action"]["metadata_json"] == str(metadata_path)
        assert normalized["safe_action"]["relative_point"] == "58,86"


def test_login_worker_ignores_local_dispatch_override_without_explicit_env() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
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
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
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


def test_qqma_recharge_tool_rejects_scroll_without_wheel_before_history() -> None:
    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {
            "event": root / "runner_event.json",
            "command_history": root / "command_history",
            "dispatch": root / "dispatch.json",
            "purchase_plan": root / "purchase_plan.json",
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
                "agent_decision": {"screen_id": "shop_page", "relative_point": [100, 200]},
            },
        )

    assert result["status"] == "command_input_invalid"
    assert "agent_decision.wheel_delta is required for scroll_store" in result["blockers"]
    assert not paths["command_history"].exists()


def test_qqma_recharge_watchdog_observes_idle_tasks_without_poking() -> None:
    watchdog = load_repo_module("qq_agent_service/app/qqma_recharge_watchdog.py")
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
    watchdog = load_repo_module("qq_agent_service/app/qqma_recharge_watchdog.py")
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
        bootstrap_path = history / "20260627T090000000000Z_continue_to_shop.json"
        bootstrap_path.write_text(json.dumps({"action": "continue_to_shop"}), encoding="utf-8")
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
    watchdog = load_repo_module("qq_agent_service/app/qqma_recharge_watchdog.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        watchdog.RUN_ARTIFACT_ROOT = root
        watchdog.STATE_PATH = root / "watchdog_state.json"
        result = watchdog.run_once(now=1200)

    assert result == {"checked": 0, "watchdog_pokes_submitted": 0, "watchdog_disabled": True}


def test_login_worker_terminal_result_closes_intervention_report() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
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


def test_recharge_runner_control_contract_exposes_local_first_flow_framework() -> None:
    runner = load_repo_module("qq_agent_service/app/qqma_recharge_runner.py")
    contract = runner.build_runner_control_contract("qqma-recharge-ARMTEST", "ARMTEST")
    flow = contract["runner_local_first_flow"]

    assert flow["owner"] == "runner local OCR/vision purchase flow + QQMA bottleneck intervention"
    assert flow["source"] == "QQMA 代充订单链路 Canonical"
    assert flow["canonical_doc"] == "docs/qqma_recharge_order_flow_canonical.md"
    assert flow["qqma_boundary"].startswith("One QQMA session monitors the order from start.")
    assert "Runner owns normal OCR/vision purchase flow" in flow["qqma_boundary"]
    assert flow["product_selection_policy"]["owner"] == "runner local OCR/vision first; QQMA only for explicit intervention bottlenecks"
    assert flow["runner_local_first_macro_policy"]["lobby_profile_continue_to_shop"].startswith("runner must ignore QQMA free coordinates")
    assert flow["shop_category_labels"] == [
        "当红爆款",
        "优惠",
        "单人优惠",
        "资源",
        "坦克",
        "金币",
        "高级账号",
        "集装箱",
    ]
    assert flow["shop_category_candidate_policy"]["search_categories_field"] == "shop_category_candidates"
    assert flow["shop_category_candidate_policy"]["search_categories_legacy_inputs"] == ["ingame_shop_category_hint", "category"]
    assert "two passes" in flow["shop_category_candidate_policy"]["search_order"]
    assert flow["step_screen_candidate_policy"]["steps"]["post_login_loading_check"] == ["loading_page"]
    assert "loading_page" not in flow["step_screen_candidate_policy"]["steps"]["post_login_popup_check"]
    assert flow["step_screen_candidate_policy"]["steps"]["open_shop_result_check"] == ["shop_page"]
    assert flow["screen_macros"]["payment_page"] == ["advance_runner"]
    assert flow["screen_macros"]["login_page"] == ["advance_runner"]
    assert "continue_to_shop" not in flow["screen_macros"]["login_page"]
    assert flow["screen_macros"]["loading_page"] == ["advance_runner"]
    assert set(flow["screen_macros"]).issubset(set(flow["screen_visual_anchors"]))
    assert flow["screen_visual_anchors"]["login_page"]["primary"] == [
        "center credential fields",
        "green login button",
        "bottom orange server label",
    ]
    assert "Steam checkout toolbar" in flow["screen_visual_anchors"]["login_page"]["exclude"]
    assert "同步数据" in flow["screen_visual_anchors"]["loading_page"]["ocr"]
    assert "Steam browser toolbar" in flow["screen_visual_anchors"]["payment_page"]["primary"]
    assert "in-game green buy/open button" in flow["screen_visual_anchors"]["payment_page"]["exclude"]
    assert flow["unknown_screen_tools"] == ["advance_runner"]
    assert flow["detail_next_previous_policy"] == {
        "max_next_attempts": 5,
        "on_mismatch": "advance_runner switches purchase page only inside the runner-owned macro chain and re-checks target quantity plus USD price",
        "on_exhausted": "runner terminal report",
    }
    assert flow["screen_macros"]["shop_page"] == ["select_product", "advance_runner"]
    assert flow["screen_macros"]["product_detail_page"] == ["select_product_variant", "advance_runner"]
    assert flow["screen_macros"]["payment_page"] == ["advance_runner"]
    assert flow["payment_page_policy"]["before_authorize_button_visible"] == ["advance_runner"]
    assert flow["payment_page_policy"]["after_authorize_button_visible"] == ["advance_runner"]
    assert [step["id"] for step in flow["order_flow_steps"]] == [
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
    runner = load_repo_module("qq_agent_service/app/qqma_recharge_runner.py")
    flow_module = load_repo_module("qq_agent_service/app/qqma_recharge_order_flow.py")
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
    flow_module = load_repo_module("qq_agent_service/app/qqma_recharge_order_flow.py")

    missing = set(flow_module.SCREEN_VISUAL_ANCHORS) - set(capture.SCREEN_IDS)

    assert missing == set()


def test_login_worker_post_login_overlay_requests_qqma_intervention() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
    gate = load_script("steam_wotb_qqa_dispatch_gate.py")
    dispatch = gate.evaluate_dispatch_gate(sample_qqa_order(), "确认收款 ARM202606040001").dispatch_json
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
            "purchase_plan": root / "purchase_plan.json",
            "login_agent_review": root / "login_agent_review.json",
            "command_history": root / "command_history",
        }

        def fake_login(**kwargs):
            paths["timing"].write_text(json.dumps({"submitted": False}, ensure_ascii=False), encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        def fake_post_login(_paths):
            from PIL import Image

            Image.new("RGB", (1200, 900), (25, 28, 30)).save(root / "news_popup.png")
            return {
                "ready_for_shop_bootstrap": False,
                "first_capture": {
                    "screen_id": "lobby_page",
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
        original_post_login = worker._wait_for_post_login_observation
        try:
            worker._artifact_paths = lambda _task_id: paths
            worker.arsenal_orders.create_qqma_recharge_dispatch = lambda _order_id, _operator: dispatch
            worker.arsenal_orders.get_order = lambda _order_id: {"order_id": "ARM202606040001"}
            worker._resolve_credentials = lambda _order: ("user", "password")
            worker._run_windows_login = fake_login
            worker._wait_for_post_login_observation = fake_post_login

            result = worker.run("ARM202606040001", "534612161")
        finally:
            worker._artifact_paths = original_artifact_paths
            worker.arsenal_orders.create_qqma_recharge_dispatch = original_dispatch
            worker.arsenal_orders.get_order = original_get_order
            worker._resolve_credentials = original_resolve
            worker._run_windows_login = original_login
            worker._wait_for_post_login_observation = original_post_login

        report = json.loads(paths["intervention_report"].read_text(encoding="utf-8"))
        event = json.loads(paths["event"].read_text(encoding="utf-8"))

    assert result["status"] == "post_login_not_ready"
    assert result["intervention_report"]["status"] == "needs_qqma_intervention"
    assert report["status"] == "needs_qqma_intervention"
    assert "qqma_intervention_submission" not in report
    assert report["screen_id"] == "lobby_page"
    assert report["qqma_intervention"]["use_current_screenshot"].endswith("news_popup.png")
    assert report["visual_grid"]["ok"] is True
    assert report["visual_grid"]["overlay_image"].endswith("news_popup_qqma_grid.png")
    assert report["visual_grid"]["grid_json"].endswith("news_popup_qqma_grid.json")
    assert report["visual_grid"]["command_usage"]["agent_decision.grid_cell"].startswith("RxxCyy")
    assert report["candidate_report"]["visual_grid"]["grid_json"] == report["visual_grid"]["grid_json"]
    assert report["candidate_report"]["qqma_decision_options"] == ["advance_runner", "select_product", "select_product_variant"]
    assert event["status"] == "needs_qqma_intervention"
    assert event["recommended_actions"] == ["advance_runner"]


def test_login_worker_returns_user_to_credential_collection_after_three_login_failures() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
    gate = load_script("steam_wotb_qqa_dispatch_gate.py")
    dispatch = gate.evaluate_dispatch_gate(sample_qqa_order(), "确认收款 ARM202606040001").dispatch_json
    assert dispatch is not None
    dispatch["region"] = "asia"
    order = {
        "order_id": "ARM202606040001",
        "user_id": "10001",
        "wotb_account": {"server": "asia"},
    }
    login_calls: list[dict[str, object]] = []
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
            "purchase_plan": root / "purchase_plan.json",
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
        original_set_session = worker.arsenal_orders.set_session
        original_send_private = worker.send_private_reply
        try:
            worker._artifact_paths = lambda _task_id: paths
            worker.arsenal_orders.create_qqma_recharge_dispatch = lambda _order_id, _operator: dispatch
            worker.arsenal_orders.get_order = lambda _order_id: dict(order)
            worker._resolve_credentials = lambda _order: ("user", "wrong-password")
            worker._run_windows_login = fake_login
            worker.arsenal_orders.set_session = lambda user_id, session: sessions.append((str(user_id), dict(session)))
            worker.send_private_reply = lambda user_id, text, **kwargs: sent.append((str(user_id), str(text), dict(kwargs))) or {"success": True}

            result = worker.run("ARM202606040001", "534612161")
        finally:
            worker._artifact_paths = original_artifact_paths
            worker.arsenal_orders.create_qqma_recharge_dispatch = original_dispatch
            worker.arsenal_orders.get_order = original_get_order
            worker._resolve_credentials = original_resolve
            worker._run_windows_login = original_login
            worker.arsenal_orders.set_session = original_set_session
            worker.send_private_reply = original_send_private

        status = json.loads(paths["status"].read_text(encoding="utf-8"))
        event = json.loads(paths["event"].read_text(encoding="utf-8"))

    assert len(login_calls) == 3
    expected_retry_points = {
        "email_point": [410, 320],
        "password_point": [410, 410],
        "login_button_point": [410, 500],
    }
    assert login_calls[0].get("agent_decision") is None
    assert login_calls[1].get("agent_decision") == expected_retry_points
    assert login_calls[2].get("agent_decision") == expected_retry_points
    assert [call.get("target_server") for call in login_calls] == ["asia", "asia", "asia"]
    assert status["login_attempts"][0]["reused_login_control_points"] is False
    assert status["login_attempts"][1]["reused_login_control_points"] is True
    assert status["login_attempts"][2]["reused_login_control_points"] is True
    assert result["status"] == "login_failed_credentials_requested"
    assert status["status"] == "login_failed_credentials_requested"
    assert event["status"] == "login_failed_credentials_requested"
    assert sessions == [("10001", {"step": "collect_credentials", "order_id": "ARM202606040001"})]
    assert sent and sent[0][0] == "10001"
    assert "登录失败" in sent[0][1]
    assert "连续尝试 3 次" in sent[0][1]
    assert "第一行：登录邮箱" in sent[0][1]
    assert ".com 后面的内容会作为密码" in sent[0][1]
    assert sent[0][2]["source"] == "qqma_recharge_login_failed"


def test_login_worker_suppresses_credential_prompt_for_validation_dispatch_login_failure() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
    gate = load_script("steam_wotb_qqa_dispatch_gate.py")
    dispatch = gate.evaluate_dispatch_gate(sample_qqa_order(), "确认收款 ARM202606040001").dispatch_json
    assert dispatch is not None
    dispatch["target_server"] = "asia"
    dispatch["credential_resolution"] = {"owner": "validation_runtime_encrypted"}
    dispatch["suppress_login_failure_user_notification"] = True
    dispatch["wotb_account"] = {
        "login_account": "validation@example.invalid",
        "account_passwords": {"password_ciphertext": "encrypted"},
    }
    login_calls: list[dict[str, object]] = []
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
            "purchase_plan": root / "purchase_plan.json",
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
        original_set_session = worker.arsenal_orders.set_session
        original_send_private = worker.send_private_reply
        try:
            worker._artifact_paths = lambda _task_id: paths
            worker.arsenal_orders.create_qqma_recharge_dispatch = lambda _order_id, _operator: dispatch
            worker.arsenal_orders.get_order = lambda _order_id: None
            worker._resolve_credentials = lambda _order: ("user", "wrong-password")
            worker._run_windows_login = fake_login
            worker.arsenal_orders.set_session = lambda user_id, session: sessions.append((str(user_id), dict(session)))
            worker.send_private_reply = lambda user_id, text, **kwargs: sent.append((str(user_id), str(text), dict(kwargs))) or {"success": True}

            result = worker.run("ARM202606040001", "534612161")
        finally:
            worker._artifact_paths = original_artifact_paths
            worker.arsenal_orders.create_qqma_recharge_dispatch = original_dispatch
            worker.arsenal_orders.get_order = original_get_order
            worker._resolve_credentials = original_resolve
            worker._run_windows_login = original_login
            worker.arsenal_orders.set_session = original_set_session
            worker.send_private_reply = original_send_private

        marker = json.loads((root / "status_login_failure_notified.json").read_text(encoding="utf-8"))

    assert len(login_calls) == 3
    assert [call.get("target_server") for call in login_calls] == ["asia", "asia", "asia"]
    assert login_calls[0].get("wait_launch_seconds") == worker.DEFAULT_WAIT_LOGIN_READY_SECONDS
    assert [call.get("wait_launch_seconds") for call in login_calls[1:]] == [
        worker.LOGIN_RETRY_WAIT_LOGIN_READY_SECONDS,
        worker.LOGIN_RETRY_WAIT_LOGIN_READY_SECONDS,
    ]
    assert result["status"] == "login_failed_credentials_requested"
    assert result["user_notification"]["suppressed"] is True
    assert marker["suppressed"] is True
    assert sessions == []
    assert sent == []


def test_login_worker_runs_post_login_shop_bootstrap_before_qqma_loop() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
    actions: list[str] = []

    def fake_store_page_action(paths, command_path):
        command = json.loads(Path(command_path).read_text(encoding="utf-8"))
        actions.append(command["action"])
        if command["action"] == "continue_to_shop":
            assert command["agent_decision"]["relative_point"] == [1968, 112]
        else:
            raise AssertionError(f"unexpected bootstrap action: {command['action']}")
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({
                "ok": True,
                "action": command["action"],
                "screen_id": "lobby_page",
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
                "screen_id": "unknown",
            }),
            stderr="",
        )

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {
            "command": root / "command.json",
            "command_history": root / "command_history",
            "event": root / "runner_event.json",
            "purchase_plan": root / "purchase_plan.json",
        }
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "store_entry_hint": "top_right_shop_cart",
        }
        post_login = {
            "ready_for_shop_bootstrap": True,
            "shop_cart_point": [1968, 112],
            "first_capture": {"screenshot_path": "/tmp/lobby.png", "screen_id": "lobby_page"},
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

        history = sorted(path.name for path in paths["command_history"].glob("*.json"))

    assert result["status"] == "post_login_shop_bootstrap_executed"
    assert result["executed"] is True
    assert result["result"]["post_action_capture"]["screen_id"] == "unknown"
    assert actions == ["continue_to_shop"]
    assert sum(name.endswith("_continue_to_shop.json") for name in history) == 1
    assert not paths["command"].exists()


def test_login_worker_defaults_post_login_bootstrap_to_visible_shop_cart() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
    actions: list[str] = []

    def fake_store_page_action(paths, command_path):
        command = json.loads(Path(command_path).read_text(encoding="utf-8"))
        actions.append(command["action"])
        assert command["agent_decision"]["relative_point"] == [1231, 72]
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"ok": True, "action": command["action"], "screen_id": "lobby_page"}),
            stderr="",
        )

    def fake_capture(_paths):
        return SimpleNamespace(returncode=0, stdout=json.dumps({"screen_id": "shop_page"}), stderr="")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {
            "command": root / "command.json",
            "command_history": root / "command_history",
            "event": root / "runner_event.json",
            "purchase_plan": root / "purchase_plan.json",
        }
        dispatch = {"task_id": "qqma-recharge-ARMTEST", "source_order_id": "ARMTEST"}
        post_login = {
            "ready_for_shop_bootstrap": True,
            "shop_cart_point": [1231, 72],
            "first_capture": {"screenshot_path": "/tmp/lobby.png", "screen_id": "lobby_page"},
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
    assert actions == ["continue_to_shop"]


def test_login_worker_runs_target_category_bootstrap_after_shop_entry() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
    actions: list[dict] = []
    fast_clicks: list[dict] = []

    class FakeRunner:
        @staticmethod
        def enrich_metadata_with_ocr(metadata, **_kwargs):
            return metadata

        @staticmethod
        def infer_screen_id(metadata):
            metadata["screen_id"] = "shop_page"
            return metadata

        @staticmethod
        def category_point_from_metadata(metadata, category):
            assert category == "discount"
            return {
                "ok": True,
                "category": "discount",
                "label": "优惠",
                "relative_point": [71, 315],
                "screen_id": "shop_page",
                "reason": "weak visual category rail slot 2: 优惠",
            }

    def fake_store_page_action(paths, command_path):
        command = json.loads(Path(command_path).read_text(encoding="utf-8"))
        actions.append(command)
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({
                "ok": True,
                "action": command["action"],
                "screen_id": "shop_page",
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
                "screen_id": "shop_page",
            }),
            stderr="",
        )

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "shop.json"
        image_path = root / "shop.png"
        metadata_path.write_text(json.dumps({"screen_id": "unknown", "image_path": str(image_path)}), encoding="utf-8")
        image_path.write_bytes(b"placeholder")
        paths = {
            "command": root / "command.json",
            "command_history": root / "command_history",
            "event": root / "runner_event.json",
            "purchase_plan": root / "purchase_plan.json",
        }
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
                    "screen_id": "unknown",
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
    assert result["target_category"] == "discount"
    assert actions == []
    assert fast_clicks == [{"capture": {"metadata_path": str(metadata_path), "screenshot_path": str(image_path), "screen_id": "unknown"}, "relative_point": [71, 315], "action_label": "continue_to_shop"}]
    assert sum(name.endswith("_continue_to_shop.json") for name in history) == 1


def test_autonomous_runner_scrolls_after_target_category_entry_without_visual_handoff() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")

    class FakeRunner:
        SHOP_CATEGORY_SLOTS = [("discount", "优惠"), ("container", "集装箱")]

        @staticmethod
        def enrich_metadata_with_ocr(metadata, **_kwargs):
            return metadata

        @staticmethod
        def infer_screen_id(metadata):
            metadata["screen_id"] = "shop_page"
            return metadata

        @staticmethod
        def category_point_from_metadata(metadata, category):
            return {
                "ok": True,
                "category": category,
                "label": "优惠",
                "relative_point": [71, 315],
                "screen_id": "shop_page",
            }

        @staticmethod
        def default_store_scroll_decision(metadata, wheel_delta=None):
            return {"screen_id": "shop_page", "relative_point": [727, 584], "wheel_delta": wheel_delta or -5}

        @staticmethod
        def default_store_scroll_decision(metadata, wheel_delta=None):
            return {"screen_id": "shop_page", "relative_point": [727, 584], "wheel_delta": wheel_delta or -5}

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "shop.json"
        image_path = root / "shop.png"
        image_path.write_bytes(b"placeholder")
        metadata_path.write_text(
            json.dumps({"screen_id": "shop_page", "image_path": str(image_path), "metadata_path": str(metadata_path)}),
            encoding="utf-8",
        )
        paths = {"purchase_plan": root / "qqma-recharge-ARMTEST_purchase_plan.json"}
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
                "screen_id": "shop_page",
            },
        }
        state = {"categories_entered": ["discount"]}

        original_load_runner = worker._load_store_page_runner
        try:
            worker._load_store_page_runner = lambda: FakeRunner
            first = worker._build_autonomous_next_command(dispatch, paths, last_result, state)
            second = worker._build_autonomous_next_command(dispatch, paths, last_result, state)
        finally:
            worker._load_store_page_runner = original_load_runner

    assert first["action"] == "scroll_store"
    assert "category_entry_product_handoff_completed" not in state
    assert second["action"] == "scroll_store"


def test_autonomous_runner_merges_entered_categories_from_command_history() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")

    class FakeRunner:
        SHOP_CATEGORY_SLOTS = [("discount", "优惠"), ("container", "集装箱")]

        @staticmethod
        def enrich_metadata_with_ocr(metadata, **_kwargs):
            return metadata

        @staticmethod
        def infer_screen_id(metadata):
            metadata["screen_id"] = "shop_page"
            return metadata

        @staticmethod
        def category_point_from_metadata(metadata, category):
            return {
                "ok": True,
                "category": category,
                "label": "优惠",
                "relative_point": [71, 315],
                "screen_id": "shop_page",
            }

        @staticmethod
        def default_store_scroll_decision(metadata, wheel_delta=None):
            return {"screen_id": "shop_page", "relative_point": [727, 584], "wheel_delta": wheel_delta or -5}

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "shop.json"
        image_path = root / "shop.png"
        image_path.write_bytes(b"placeholder")
        metadata_path.write_text(
            json.dumps({"screen_id": "shop_page", "image_path": str(image_path), "metadata_path": str(metadata_path)}),
            encoding="utf-8",
        )
        history_dir = root / "history"
        history_dir.mkdir()
        (history_dir / "20260707T071739569161Z_continue_to_shop.json").write_text(
            json.dumps(
                {
                    "action": "continue_to_shop",
                    "agent_decision": {
                        "target_category": "discount",
                        "relative_point": [71, 315],
                        "screen_id": "shop_page",
                    },
                }
            ),
            encoding="utf-8",
        )
        paths = {"purchase_plan": root / "qqma-recharge-ARMTEST_purchase_plan.json", "command_history": history_dir}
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
                "screen_id": "shop_page",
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


def test_autonomous_runner_uses_dispatch_shop_category_candidate_order() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")

    class FakeRunner:
        SHOP_CATEGORY_SLOTS = [("discount", "优惠"), ("hot", "当红爆款"), ("container", "集装箱")]

        @staticmethod
        def enrich_metadata_with_ocr(metadata, **_kwargs):
            return metadata

        @staticmethod
        def infer_screen_id(metadata):
            metadata["screen_id"] = "shop_page"
            return metadata

        @staticmethod
        def category_point_from_metadata(metadata, category):
            return {
                "ok": True,
                "category": category,
                "label": category,
                "relative_point": [71, 315],
                "screen_id": "shop_page",
            }

        @staticmethod
        def default_store_scroll_decision(metadata, wheel_delta=None):
            return {"screen_id": "shop_page", "relative_point": [727, 584], "wheel_delta": wheel_delta or -5}

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "shop.json"
        image_path = root / "shop.png"
        image_path.write_bytes(b"placeholder")
        metadata_path.write_text(
            json.dumps({
                "screen_id": "shop_page",
                "image_path": str(image_path),
                "metadata_path": str(metadata_path),
                "shop_column": "discount",
            }),
            encoding="utf-8",
        )
        paths = {"purchase_plan": root / "qqma-recharge-ARMTEST_purchase_plan.json"}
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
                "screen_id": "shop_page",
            },
        }
        state = {
            "categories_entered": ["discount"],
            "category_entry_product_handoff_completed_by_category": {"discount": True},
            "scrolls_by_category": {"discount": 2},
        }

        original_load_runner = worker._load_store_page_runner
        try:
            worker._load_store_page_runner = lambda: FakeRunner
            command = worker._build_autonomous_next_command(dispatch, paths, last_result, state)
        finally:
            worker._load_store_page_runner = original_load_runner

    assert command["action"] == "continue_to_shop"
    assert command["agent_decision"]["target_category"] == "container"
    assert state["categories_entered"] == ["discount", "container"]


def test_autonomous_runner_uses_state_current_category_when_metadata_lacks_selected_column() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")

    class FakeRunner:
        SHOP_CATEGORY_SLOTS = [("discount", "优惠"), ("container", "集装箱")]

        @staticmethod
        def enrich_metadata_with_ocr(metadata, **_kwargs):
            return metadata

        @staticmethod
        def infer_screen_id(metadata):
            metadata["screen_id"] = "shop_page"
            return metadata

        @staticmethod
        def category_point_from_metadata(metadata, category):
            raise AssertionError(f"must not switch category again: {category}")

        @staticmethod
        def default_store_scroll_decision(metadata, wheel_delta=None):
            return {"screen_id": "shop_page", "relative_point": [727, 584], "wheel_delta": wheel_delta or -5}

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "shop.json"
        image_path = root / "shop.png"
        image_path.write_bytes(b"placeholder")
        metadata_path.write_text(
            json.dumps({"screen_id": "shop_page", "image_path": str(image_path), "metadata_path": str(metadata_path)}),
            encoding="utf-8",
        )
        paths = {"purchase_plan": root / "qqma-recharge-ARMTEST_purchase_plan.json"}
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "超赞！集装箱 x10",
            "product_category": "discount",
            "ingame_shop_category_hint": "discount",
            "shop_category_candidates": ["discount", "container"],
        }
        last_result = {
            "action": "continue_to_shop",
            "post_action_capture": {
                "metadata_path": str(metadata_path),
                "screenshot_path": str(image_path),
                "screen_id": "shop_page",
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


def test_login_worker_autonomous_category_keys_cover_live_shop_rail() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
    runner = load_script("steam_wotb_store_page_runner.py")

    live_rail_categories = {key for key, _label in runner.SHOP_CATEGORY_SLOTS}

    assert worker.AUTONOMOUS_CATEGORY_KEYS == live_rail_categories


def test_recharge_dispatcher_has_no_intervention_prompt_submitter() -> None:
    dispatcher = load_repo_module("qq_agent_service/app/qqma_recharge_dispatcher.py")
    assert not hasattr(dispatcher, "submit_intervention_report")


def test_recharge_dispatcher_uses_order_isolated_session() -> None:
    dispatcher = load_repo_module("qq_agent_service/app/qqma_recharge_dispatcher.py")
    captured: dict[str, object] = {}

    def fake_generate_reply(payload: dict, timeout_seconds: int = 8) -> dict:
        captured["session_key"] = str(payload.get("persistent_session_key") or "")
        captured["persistent_submit_only"] = payload.get("persistent_submit_only")
        captured["timeout_seconds"] = timeout_seconds
        return {"run_id": "sync-run-1", "session_key": captured["session_key"]}

    from qq_agent_service.app import model_backend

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

    assert result["session_key"] == "agent:qqmanageragent:recharge:ARM202606082210213A01"
    assert captured["session_key"] == result["session_key"]
    assert captured["persistent_submit_only"] is True
    assert captured["timeout_seconds"] == dispatcher.RECHARGE_SESSION_SUBMIT_TIMEOUT_SECONDS
    assert captured["timeout_seconds"] <= 20
    assert result["session_key"] != dispatcher.RECHARGE_SESSION_KEY_PREFIX


def test_recharge_dispatcher_submit_only_is_canonical_fast_path() -> None:
    dispatcher = load_repo_module("qq_agent_service/app/qqma_recharge_dispatcher.py")
    captured: list[dict[str, object]] = []

    def fake_submit(
        content: str,
        *,
        operator_user_id: str,
        source_order_id: str,
        timeout_seconds: int = dispatcher.RECHARGE_SESSION_SUBMIT_TIMEOUT_SECONDS,
    ) -> dict:
        captured.append({
            "content": content,
            "operator_user_id": operator_user_id,
            "source_order_id": source_order_id,
            "timeout_seconds": timeout_seconds,
        })
        return {"submitted": True, "session_key": "agent:qqmanageragent:recharge:ARMTEST", "run_id": "run-1", "reason": "submitted_to_qqma_session"}

    original_submit = dispatcher._submit_to_recharge_session
    try:
        dispatcher._submit_to_recharge_session = fake_submit
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "超赞集装箱",
            "shop_category_candidates": ["discount", "container"],
            "final_purchase_execution": {"skip_click_execution": True},
        }
        first = dispatcher.submit_recharge_dispatch(dispatch, operator_user_id="534612161", runner_info={"started": True, "pid": 12345, "mode": "autonomous_login_bootstrap"})
    finally:
        dispatcher._submit_to_recharge_session = original_submit

    assert first["submitted"] is True
    assert len(captured) == 1
    assert captured[0]["timeout_seconds"] == dispatcher.RECHARGE_SESSION_SUBMIT_TIMEOUT_SECONDS
    content = str(captured[0]["content"])
    assert "tool_names: observe_page" not in content
    assert "tool_names: start_login_runner" not in content
    assert "tool_names: dismiss_popup, retry_server_connect, continue_to_shop" in content
    assert "只有 runner_event/intervention_report 明确 status=needs_qqma_intervention" in content
    assert "tool_names: observe_page, dismiss_popup" not in content
    assert "第一步必须调用 start_login_runner" not in content
    assert "订单入口已启动 runner" in content
    assert "默认只监控" in content
    assert "runner：已由订单入口自主启动" in content
    assert "QQMA 从现在开始监控 runner_event/intervention_report" in content
    assert "默认由 runner 本地 OCR/视觉跑完整代充链路" in content
    assert len(content) < 2600
    assert content.count("suggested_next_tools") <= 4


def test_recharge_dispatcher_has_no_watchdog_poke_submitter() -> None:
    dispatcher = load_repo_module("qq_agent_service/app/qqma_recharge_dispatcher.py")

    assert not hasattr(dispatcher, "submit_recharge_watchdog_poke")


def test_recharge_dispatcher_does_not_treat_persistent_unavailable_as_submitted() -> None:
    dispatcher = load_repo_module("qq_agent_service/app/qqma_recharge_dispatcher.py")

    def fake_generate_reply(payload: dict, timeout_seconds: int = 8) -> dict:
        return {
            "reason": "persistent_unavailable",
            "session_key": str(payload.get("persistent_session_key") or ""),
        }

    from qq_agent_service.app import model_backend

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

    assert result["submitted"] is False
    assert result["reason"] == "persistent_unavailable"
    assert result["session_key"] == "agent:qqmanageragent:recharge:ARM202606082210213A01"


def test_recharge_backend_uses_runner_command_contract_not_qq_chat_json() -> None:
    backend = load_repo_module("qq_agent_service/app/openclaw_persistent_backend.py")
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
    assert "QQMA_QQA_TOOL_ACCESS_SYSTEM_PROMPT" not in prompt
    assert len(prompt) < 500


def test_store_page_runner_confirms_agent_verified_payment_with_live_final_execution() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {
            "target_product_name": "进阶战令",
            "max_usd_price": "6.99",
            "payment_confirmation": {"confirmed": True},
            "order_authorization": {"authorized": True},
            "final_purchase_execution": {"authorized": True, "mode": "live"},
        },
        {
            "action": "confirm_payment",
            "target_product_name": "进阶战令",
            "agent_decision": {
                "screen_id": "payment_page",
                "product_name": "进阶战令",
                "price_text": "$6.99",
                "relative_point": [840, 760],
            },
        },
        {"screen_id": "payment_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert report.ok is True
    assert report.purchase_plan["next_command"] == "confirm_payment"
    assert report.relative_point == [840, 760]
    assert report.absolute_point == [940, 960]


def test_store_page_runner_blocks_stale_dispatch_for_new_command_target() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
        {
            "action": "click_product_buy",
            "target_product_name": "高度警戒",
            "agent_decision": {
                "screen_id": "product_page",
                "product_name": "进阶战令",
                "price_text": "$6.99",
                "relative_point": [1485, 1195],
            },
        },
        {"screen_id": "product_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert report.ok is False
    assert "command target_product_name does not match dispatch target_product_name" in report.blockers
    assert "agent decision product_name does not match command target_product_name" in report.blockers


def test_store_page_runner_accepts_gold_amount_separator_variant_buy_decision() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "6,000金币", "max_usd_price": "16.99"},
        {
            "action": "click_product_buy",
            "target_product_name": "6,000金币",
            "agent_decision": {
                "screen_id": "product_detail_page",
                "product_name": "6000金币",
                "variant_label": "6000金币",
                "price_text": "$16.99",
                "relative_point": [1060, 873],
            },
        },
        {"screen_id": "product_detail_page", "window_rect": [100, 200, 1200, 900]},
        execute=False,
    )
    assert report.ok is True
    assert report.purchase_plan["next_command"] == "select_product"
    assert report.relative_point == [1060, 873]


def test_store_page_runner_accepts_250_gold_promo_title_for_250_gold_target() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    report = runner.build_store_page_action(
        {"target_product_name": "250金币", "max_usd_price": "0.99"},
        {
            "action": "click_product_buy",
            "target_product_name": "250金币",
            "agent_decision": {
                "screen_id": "product_detail_page",
                "product_name": "250金币=500金币！",
                "variant_label": "250金币",
                "price_text": "$0.99",
                "relative_point": [1000, 872],
            },
        },
        {"screen_id": "product_detail_page", "window_rect": [0, 0, 1298, 1007]},
        execute=False,
    )
    assert report.ok is True


def test_login_worker_recovers_gold_visual_anchor_overscroll_before_switching_category() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        image_path = root / "shop.png"
        Image.new("RGB", (1298, 1007), (30, 32, 34)).save(image_path)
        paths = {"purchase_plan": root / "purchase_plan.json"}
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
                "screen_id": "shop_page",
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
    assert state["gold_visual_anchor_handoff"]["target_product_name"] == "6,000金币"


def test_login_worker_has_no_payment_boundary_hold_adapter() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
    forbidden = "_payment_boundary_" + "pa" + "use" + "_logout_command"
    assert not hasattr(worker, forbidden)


def test_login_worker_generates_generic_detail_variant_command() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
    command = worker._autonomous_variant_command(
        {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "目标礼包 x5",
            "expected_usd_price": "24.99",
            "max_usd_price": "24.99",
        },
        {
            "screen_id": "product_detail_page",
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
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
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
        {"screen_id": "product_detail_page"},
    )
    assert command is None


def test_login_worker_returns_to_shop_when_detail_has_no_usd_marker() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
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
        paths = {"purchase_plan": root / "purchase_plan.json"}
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
                    "screen_id": "product_detail_page",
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


def test_login_worker_switches_detail_purchase_page_five_times_before_handoff() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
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
                    "screen_id": "unknown",
                    "image_path": str(image_path),
                    "ocr_text": "$34.99",
                    "window_rect": [0, 0, 1298, 1007],
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        paths = {"purchase_plan": root / "purchase_plan.json"}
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
                "screen_id": "product_detail_page",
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
    assert state["detail_purchase_page_switch_handoff"]["attempts"] == 5
    assert state["detail_purchase_page_switch_handoff"]["max_attempts"] == 5
    assert state["detail_purchase_page_switch_handoff"]["required_agent_command"] == "abort_with_report"


def test_login_worker_keeps_limited_bundle_scanning_after_first_container_scroll() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {"purchase_plan": root / "purchase_plan.json"}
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
                    "screen_id": "shop_page",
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
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        paths = {"purchase_plan": root / "purchase_plan.json"}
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
                "action": "continue_to_shop",
                "post_action_capture": {
                    "screen_id": "shop_page",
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


def test_store_page_runner_extracts_gold_usd_visual_anchor_from_real_6000_screenshot() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    planner = load_script("steam_wotb_purchase_planner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260606T163524Z.png"
    if not image_path.exists():
        return
    metadata = runner.infer_screen_id(runner.enrich_metadata_with_ocr({
        "screen_id": "unknown",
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
    metadata = runner.infer_screen_id(runner.enrich_metadata_with_ocr({
        "screen_id": "unknown",
        "image_path": str(image_path),
        "window_rect": [0, 0, 1298, 1007],
    }))
    assert metadata["screen_id"] == "product_detail_page"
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


def test_store_page_runner_ignores_background_green_when_finding_buy_button() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260608T052341Z.png"
    if not image_path.exists():
        return

    metadata = runner.infer_screen_id(runner.enrich_metadata_with_ocr({
        "screen_id": "unknown",
        "image_path": str(image_path),
        "window_rect": [0, 0, 1298, 1007],
    }))

    assert metadata["screen_id"] == "product_detail_page"
    assert runner.green_product_buy_button_point(str(image_path)) == [1000, 872]

    candidate = runner.visual_target_detail_buy_candidate(
        {"target_product_name": "250金币", "max_usd_price": "0.99"},
        metadata,
    )
    assert candidate is not None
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
        metadata = runner.infer_screen_id({"screen_id": "unknown", "image_path": str(image_path), "window_rect": [0, 0, 1200, 900]})
    assert metadata["screen_id"] == "shop_page"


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

        metadata = runner.infer_screen_id({"screen_id": "unknown", "image_path": str(image_path), "window_rect": [0, 0, 1298, 1007]})
    assert metadata["screen_id"] == "login_page"
    assert metadata["screen_inference"]["method"] == "visual_login_frame"


def test_store_page_runner_real_logout_login_page_is_not_lobby_fallback() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260705T232747Z.png"
    if not image_path.exists():
        return

    metadata = runner.infer_screen_id(runner.enrich_metadata_with_ocr({
        "screen_id": "unknown",
        "image_path": str(image_path),
        "window_rect": [631, 216, 1298, 1007],
    }))

    assert metadata["screen_id"] == "login_page"
    assert metadata["screen_inference"]["method"] in {"visual_login_frame", "ocr_keywords"}


def test_store_page_runner_real_sync_loading_page_is_not_shop_page() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260706T031021Z.png"
    if not image_path.exists():
        return

    metadata = runner.infer_screen_id(runner.enrich_metadata_with_ocr({
        "screen_id": "unknown",
        "image_path": str(image_path),
        "window_rect": [631, 216, 1298, 1007],
    }))

    assert metadata["screen_id"] == "loading_page"
    assert metadata["screen_inference"]["method"] in {"visual_loading_frame", "ocr_keywords"}


def test_store_page_runner_real_connection_loading_page_is_not_shop_page() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260706T113146Z.png"
    if not image_path.exists():
        return

    metadata = runner.infer_screen_id(runner.enrich_metadata_with_ocr({
        "screen_id": "unknown",
        "image_path": str(image_path),
        "window_rect": [631, 216, 1298, 1007],
    }))

    assert metadata["screen_id"] == "loading_page"
    assert metadata["screen_inference"]["method"] == "visual_loading_frame"


def test_store_page_runner_real_lobby_page_uses_visual_anchor_not_window_fallback() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260705T221550Z.png"
    if not image_path.exists():
        return

    metadata = runner.infer_screen_id({
        "screen_id": "unknown",
        "image_path": str(image_path),
        "window_rect": [631, 216, 1298, 1007],
    })

    assert metadata["screen_id"] == "lobby_page"
    assert metadata["screen_inference"]["method"] == "visual_lobby_frame"


def test_store_page_runner_real_shop_page_with_quantity_text_stays_shop_page() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260705T105432Z.png"
    if not image_path.exists():
        return

    metadata = runner.infer_screen_id(runner.enrich_metadata_with_ocr({
        "screen_id": "unknown",
        "image_path": str(image_path),
        "window_rect": [631, 216, 1298, 1007],
    }))

    assert metadata["screen_id"] == "shop_page"
    assert metadata["screen_inference"]["method"] == "visual_store_frame"


def test_store_page_runner_normalizes_wsl_unc_capture_paths() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    metadata = runner.normalize_metadata_paths({
        "screen_id": "unknown",
        "image_path": r"\\wsl.localhost\Ubuntu-22.04\home\leon\OpenClawWorkspaces\QQAgent\artifacts\store.png",
        "metadata_path": r"\\wsl$\Ubuntu-22.04\home\leon\OpenClawWorkspaces\QQAgent\artifacts\store.json",
    })
    assert metadata["image_path"] == "/home/leon/OpenClawWorkspaces/QQAgent/artifacts/store.png"
    assert metadata["metadata_path"] == "/home/leon/OpenClawWorkspaces/QQAgent/artifacts/store.json"
    assert metadata["windows_image_path"].startswith(r"\\wsl.localhost")
    assert metadata["windows_metadata_path"].startswith(r"\\wsl$")


def test_store_page_runner_infers_spaced_hot_heading_as_shop_page() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    metadata = runner.infer_screen_id({"screen_id": "unknown", "ocr_text": "久生 生 当红 爆 款"})
    assert metadata["screen_id"] == "shop_page"
    assert metadata["screen_inference"]["method"] == "ocr_keywords"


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
        for y in (190, 270, 350, 430, 510, 590, 690, 770):
            draw.ellipse([45, y, 90, y + 45], fill=(230, 232, 234))
        image.save(image_path)

        located = runner.category_point_from_metadata(
            {"screen_id": "shop_page", "image_path": str(image_path), "window_rect": [0, 0, 1200, 900]},
            "discount",
        )
        single = runner.category_point_from_metadata(
            {"screen_id": "shop_page", "image_path": str(image_path), "window_rect": [0, 0, 1200, 900]},
            "单人优惠",
        )
        container = runner.category_point_from_metadata(
            {"screen_id": "shop_page", "image_path": str(image_path), "window_rect": [0, 0, 1200, 900]},
            "container",
        )
    assert located["ok"] is True
    assert located["category"] == "discount"
    assert located["label"] == "优惠"
    assert located["relative_point"] == [66, 282]
    assert single["category"] == "single_discount"
    assert single["label"] == "单人优惠"
    assert single["relative_point"] == [66, 365]
    assert container["category"] == "container"
    assert container["label"] == "集装箱"
    assert container["relative_point"] == [66, 772]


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

        metadata = runner.infer_screen_id({"screen_id": "unknown", "image_path": str(image_path), "ocr_text": "$8.99", "window_rect": [0, 0, 1298, 1007]})
        assert runner.green_product_buy_button_point(str(image_path)) == [1062, 872]
    assert metadata["screen_id"] == "product_detail_page"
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

        metadata = runner.infer_screen_id({"screen_id": "unknown", "image_path": str(image_path), "ocr_text": "金币 500", "window_rect": [0, 0, 1298, 1007]})
    assert metadata["screen_id"] != "product_detail_page"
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
                    "screen_id": "product_detail_page",
                    "reason": "non-USD product detail; return to shop and select another same-title candidate",
                },
            },
            {"screen_id": "unknown", "image_path": str(image_path), "ocr_text": "金币 500", "window_rect": [0, 0, 1298, 1007]},
            execute=False,
        )

    assert report.ok is True
    assert report.action == "return_to_shop"
    assert report.relative_point == [99, 153]
    assert "missing USD price marker" in " ".join(report.purchase_plan["non_usd_detail_recovery"]["metadata_blockers"])


def test_store_page_runner_visual_profile_becomes_profile_page_from_real_screenshot() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/actual_logout_validation/unknown_20260704T234118Z.png"
    if not image_path.exists():
        return

    metadata = runner.infer_screen_id(runner.enrich_metadata_with_ocr({
        "screen_id": "unknown",
        "image_path": str(image_path),
        "window_rect": [631, 216, 1298, 1007],
    }))

    assert metadata["screen_id"] == "profile_page"
    assert metadata["screen_inference"]["method"] in {"visual_profile_frame", "ocr_keywords"}


def test_store_page_runner_real_profile_stats_page_is_not_lobby_fallback() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260706T032043Z.png"
    if not image_path.exists():
        return

    metadata = runner.infer_screen_id(runner.enrich_metadata_with_ocr({
        "screen_id": "unknown",
        "image_path": str(image_path),
        "window_rect": [631, 216, 1298, 1007],
    }))

    assert metadata["screen_id"] == "profile_page"
    assert metadata["screen_inference"]["method"] == "ocr_keywords"


def test_store_page_runner_real_training_room_page_is_not_shop_page() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260706T032441Z.png"
    if not image_path.exists():
        return

    metadata = runner.infer_screen_id(runner.enrich_metadata_with_ocr({
        "screen_id": "unknown",
        "image_path": str(image_path),
        "window_rect": [631, 216, 1298, 1007],
    }))

    assert metadata["screen_id"] == "training_room_page"
    assert metadata["screen_inference"]["method"] in {"visual_training_room", "ocr_keywords"}


def test_store_page_runner_green_store_card_is_not_training_room_page() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/store_scans/unknown_20260708T153355Z.png"
    if not image_path.exists():
        return

    assert runner.training_room_visible(str(image_path)) is False
    metadata = runner.infer_screen_id(runner.enrich_metadata_with_ocr({
        "screen_id": "unknown",
        "image_path": str(image_path),
        "window_rect": [499, 156, 2074, 1607],
    }, target_product_name="进阶战令（Sierra Picada）"))

    assert metadata["screen_id"] != "training_room_page"
    assert metadata["screen_id"] in {"shop_page", "unknown"}


def test_store_page_runner_visual_product_detail_becomes_product_detail_page_from_real_screenshot() -> None:
    runner = load_script("steam_wotb_store_page_runner.py")
    image_path = ROOT / "artifacts/qqma_recharge_runs/actual_logout_validation/unknown_20260704T235217Z.png"
    if not image_path.exists():
        return

    metadata = runner.infer_screen_id(runner.enrich_metadata_with_ocr({
        "screen_id": "unknown",
        "image_path": str(image_path),
        "window_rect": [631, 216, 1298, 1007],
    }))

    assert metadata["screen_id"] == "product_detail_page"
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
        decision = runner.default_store_scroll_decision({"screen_id": "shop_page", "image_path": str(image_path)})
    assert decision["screen_id"] == "shop_page"
    assert decision["relative_point"] == [672, 522]
    assert decision["wheel_delta"] == -2400


def test_store_page_runner_agent_screen_overrides_local_screen_guess() -> None:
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
        for y in (190, 270, 350, 430, 510, 590, 690, 770):
            draw.ellipse([45, y, 90, y + 45], fill=(230, 232, 234))
        image.save(image_path)
        report = runner.build_store_page_action(
            {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
            {
                "action": "open_shop_category",
                "agent_decision": {
                    "screen_id": "shop_page",
                    "target_category": "优惠",
                    "relative_point": [74, 272],
                },
            },
            {
                "screen_id": "lobby_page",
                "window_rect": [10, 20, 1200, 900],
                "image_path": str(image_path),
            },
            execute=False,
        )
    assert report.ok is True
    assert report.screen_id == "shop_page"
    assert report.selected_column == "优惠"
    assert report.relative_point == [66, 282]


def test_store_page_runner_accepts_agent_screen_over_low_confidence_fallback() -> None:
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
        for y in (190, 270, 350, 430, 510, 590, 690, 770):
            draw.ellipse([45, y, 90, y + 45], fill=(230, 232, 234))
        image.save(image_path)
        report = runner.build_store_page_action(
            {"target_product_name": "进阶战令", "max_usd_price": "6.99"},
            {
                "action": "open_shop_category",
                "agent_decision": {
                    "screen_id": "shop_page",
                    "target_category": "高级账号",
                    "relative_point": [82, 1022],
                    "reason": "agent identified shop page from screenshot",
                },
            },
            {
                "screen_id": "lobby_page",
                "screen_inference": {"method": "window_capture_fallback", "confidence": 0.35},
                "window_rect": [313, 0, 1200, 900],
                "image_path": str(image_path),
            },
            execute=False,
        )
    assert report.ok is True
    assert report.screen_id == "shop_page"
    assert report.selected_column == "高级账号"
    assert report.relative_point == [66, 693]


def test_qqma_recharge_tool_uses_post_select_capture_when_available() -> None:
    tool = load_script("qqma_recharge_tool.py")
    result = {
        "status": "store_page_action_executed",
        "action": "select_product",
        "post_action_capture": {"screen_id": "product_detail_page"},
    }
    assert tool._suggested_next_tools(result, {}, {"payment_authorization_marker": Path("/tmp/missing"), "logout_marker": Path("/tmp/missing")}) == ["select_product_variant", "advance_runner"]


def test_qqma_recharge_tool_observes_after_product_selection_without_capture() -> None:
    tool = load_script("qqma_recharge_tool.py")
    result = {
        "status": "store_page_action_executed",
        "action": "select_product",
    }
    assert tool._suggested_next_tools(result, {}, {"payment_authorization_marker": Path("/tmp/missing"), "logout_marker": Path("/tmp/missing")}) == ["advance_runner"]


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


def test_qqma_recharge_tool_visual_handoff_allows_fast_advance_when_unsure() -> None:
    tool = load_script("qqma_recharge_tool.py")
    result = {
        "status": "runner_visual_handoff_required",
        "action": "advance_runner",
        "required_next_action": "select_product",
    }

    assert tool._suggested_next_tools(
        result,
        {},
        {"payment_authorization_marker": Path("/tmp/missing"), "logout_marker": Path("/tmp/missing")},
    ) == ["select_product", "advance_runner"]


def test_qqma_recharge_tool_compacts_visual_handoff_plan_without_local_title_reason() -> None:
    tool = load_script("qqma_recharge_tool.py")
    compact = tool._compact_purchase_plan(
        {
            "ok": True,
            "screen_id": "shop_page",
            "next_command": "select_product",
            "reason": "target title is visible in current viewport; open detail to verify USD price before payment gate",
            "matched_candidate": {
                "source": "ocr_words_target_title",
                "raw_text": "SPHT集装箱",
                "product_name": "“超赞！”集装箱 x10",
            },
        }
    )

    assert compact["next_command"] == "select_product"
    assert "target title is visible" not in compact["reason"]
    assert "runner local visual candidates are intentionally not supplied" in compact["reason"]
    assert "matched_candidate" not in compact


def test_qqma_recharge_tool_disables_login_runner_tools_for_qqma() -> None:
    tool = load_script("qqma_recharge_tool.py")
    result = {"status": "login_runner_tool_disabled", "action": "start_login_runner"}

    assert tool._suggested_next_tools(result, {}, {"payment_authorization_marker": Path("/tmp/missing"), "logout_marker": Path("/tmp/missing")}) == ["advance_runner"]
    assert "start_login_runner" not in tool.STORE_ACTIONS
    assert "retry_login" not in tool.STORE_ACTIONS


def test_qqma_recharge_tool_routes_observed_detail_to_buy_only_after_observe() -> None:
    tool = load_script("qqma_recharge_tool.py")
    result = {
        "status": "observed",
        "action": "observe_page",
        "post_action_capture": {"screen_id": "product_detail_page"},
    }
    assert tool._suggested_next_tools(result, {}, {"payment_authorization_marker": Path("/tmp/missing"), "logout_marker": Path("/tmp/missing")}) == ["select_product_variant", "advance_runner"]


def test_qqma_recharge_tool_routes_popup_screen_ids() -> None:
    tool = load_script("qqma_recharge_tool.py")
    paths = {"payment_authorization_marker": Path("/tmp/missing"), "logout_marker": Path("/tmp/missing")}
    assert tool._suggested_next_tools(
        {"status": "observed", "action": "observe_page", "post_action_capture": {"screen_id": "news_popup"}},
        {},
        paths,
    ) == ["advance_runner"]
    assert tool._suggested_next_tools(
        {"status": "observed", "action": "observe_page", "post_action_capture": {"screen_id": "product_popup"}},
        {},
        paths,
    ) == ["advance_runner"]


def test_qqma_recharge_tool_unknown_screen_hands_off_after_local_observe() -> None:
    tool = load_script("qqma_recharge_tool.py")
    paths = {"payment_authorization_marker": Path("/tmp/missing"), "logout_marker": Path("/tmp/missing")}
    suggested = tool._suggested_next_tools(
        {"status": "observed", "action": "observe_page", "post_action_capture": {"screen_id": "unknown"}},
        {},
        paths,
    )

    assert suggested == ["advance_runner"]
    assert "continue_to_shop" not in suggested
    assert "scroll_store" not in suggested
    assert "adjust_view" not in suggested
    assert "dismiss_popup" not in suggested


def test_qqma_recharge_tool_uses_post_action_capture_after_screen_macro_actions() -> None:
    tool = load_script("qqma_recharge_tool.py")
    paths = {"payment_authorization_marker": Path("/tmp/missing"), "logout_marker": Path("/tmp/missing")}
    assert tool._suggested_next_tools(
        {"status": "store_page_action_executed", "action": "dismiss_popup", "post_action_capture": {"screen_id": "shop_page"}},
        {},
        paths,
    ) == ["advance_runner"]
    for action in ("continue_to_shop", "scroll_store", "return_to_shop"):
        suggested = tool._suggested_next_tools(
            {"status": "store_page_action_executed", "action": action, "post_action_capture": {"screen_id": "shop_page"}},
            {},
            paths,
        )
        assert suggested == ["select_product", "advance_runner"]


def test_qqma_recharge_tool_compacts_runner_result_for_model() -> None:
    tool = load_script("qqma_recharge_tool.py")
    result = {
        "status": "store_page_action_executed",
        "action": "scroll_store",
        "stdout_tail": "x" * 2000,
        "stderr_tail": "y" * 2000,
        "store_action": {"screen_id": "shop_page", "screenshot_path": "/tmp/shop.png", "stdout_tail": "z" * 2000},
        "post_action_capture": {
            "ok": True,
            "screen_id": "shop_page",
            "screenshot_path": "/tmp/after.png",
            "metadata_path": "/tmp/after.json",
            "stdout_tail": "capture noise",
            "stderr_tail": "capture error noise",
        },
    }

    compact = tool._compact_result_for_model(result)

    assert compact["status"] == "store_page_action_executed"
    assert compact["store_action"]["screen_id"] == "shop_page"
    assert compact["post_action_capture"]["screenshot_path"] == "/tmp/after.png"
    assert "stdout_tail" not in compact
    assert "stdout_tail" not in compact["store_action"]
    assert "stdout_tail" not in compact["post_action_capture"]


def test_qqma_recharge_tool_blocks_third_scroll_before_category_switch() -> None:
    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        history = Path(td) / "history"
        history.mkdir()
        for name, action in (
            ("20260706T000000000000Z_continue_to_shop_tool.json", "continue_to_shop"),
            ("20260706T000001000000Z_scroll_store_tool.json", "scroll_store"),
            ("20260706T000002000000Z_scroll_store_tool.json", "scroll_store"),
        ):
            (history / name).write_text(json.dumps({"action": action}), encoding="utf-8")
        blocked = tool._state_transition_blocked("scroll_store", {"command_history": history})

    assert blocked is not None
    assert blocked["status"] == "state_transition_blocked"
    assert blocked["required_next_action"] == "advance_runner"
    assert blocked["suggested_next_tools"] == ["advance_runner"]


def test_qqma_recharge_tool_shop_suggestions_are_state_aware() -> None:
    tool = load_script("qqma_recharge_tool.py")
    with tempfile.TemporaryDirectory() as td:
        history = Path(td) / "history"
        history.mkdir()
        paths = {"command_history": history}
        assert tool._observed_next_tools("shop_page", paths) == ["select_product", "advance_runner"]
        (history / "20260706T000000000000Z_continue_to_shop_tool.json").write_text(
            json.dumps({"action": "continue_to_shop"}),
            encoding="utf-8",
        )
        for index in range(2):
            (history / f"20260706T00000{index + 1}000000Z_scroll_store_tool.json").write_text(
                json.dumps({"action": "scroll_store"}),
                encoding="utf-8",
            )
        assert tool._observed_next_tools("shop_page", paths) == ["select_product", "advance_runner"]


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
    assert duplicate_select["required_next_action"] == "advance_runner"
    assert duplicate_variant is not None
    assert duplicate_variant["required_next_action"] == "advance_runner"


def test_qqma_recharge_tool_flow_framework_keeps_eight_shop_categories() -> None:
    tool = load_script("qqma_recharge_tool.py")
    assert list(tool.RECHARGE_FLOW_CATEGORY_LABELS) == [
        "当红爆款",
        "优惠",
        "单人优惠",
        "资源",
        "坦克",
        "金币",
        "高级账号",
        "集装箱",
    ]
    assert tool._observed_next_tools("human_verification_page") == ["advance_runner"]


def test_qqma_recharge_tool_retries_product_popup_with_coordinate_intervention_after_runner_failure() -> None:
    tool = load_script("qqma_recharge_tool.py")
    paths = {"payment_authorization_marker": Path("/tmp/missing"), "logout_marker": Path("/tmp/missing")}
    assert tool._suggested_next_tools(
        {
            "status": "store_page_action_failed",
            "action": "click_product_buy",
            "store_action": {"screen_id": "product_popup"},
            "blockers": ["product popup dual-signal mismatch"],
        },
        {},
        paths,
    ) == ["advance_runner"]


def test_qqma_recharge_tool_requires_bounded_reveal_before_payment_confirm() -> None:
    tool = load_script("qqma_recharge_tool.py")
    result = {
        "status": "store_page_action_executed",
        "action": "click_product_buy",
        "store_action": {
            "screen_id": "product_detail_page",
            "post_buy_payment_reveal": {
                "executed": True,
                "wheel_delta": -360,
                "screen_id": "payment_page",
            },
        },
    }
    with tempfile.TemporaryDirectory() as td:
        paths = {
            "payment_authorization_marker": Path(td) / "missing_payment.json",
            "logout_marker": Path(td) / "missing_logout.json",
            "command_history": Path(td) / "history",
        }
        assert tool._suggested_next_tools(result, {}, paths) == ["advance_runner"]


def test_qqma_recharge_tool_allows_payment_confirm_after_bounded_reveals() -> None:
    tool = load_script("qqma_recharge_tool.py")
    result = {
        "status": "observed",
        "action": "observe_page",
        "post_action_capture": {"screen_id": "payment_page"},
    }
    with tempfile.TemporaryDirectory() as td:
        history = Path(td) / "history"
        history.mkdir()
        for index in range(2):
            (history / f"20260705T00000{index}Z_reveal_payment_authorize_tool.json").write_text(
                json.dumps({"action": "reveal_payment_authorize"}, ensure_ascii=False),
                encoding="utf-8",
            )
        paths = {
            "payment_authorization_marker": Path(td) / "missing_payment.json",
            "logout_marker": Path(td) / "missing_logout.json",
            "command_history": history,
        }
        assert tool._suggested_next_tools(result, {}, paths) == ["advance_runner"]


def test_qqma_recharge_tool_allows_payment_confirm_when_authorize_button_visible() -> None:
    tool = load_script("qqma_recharge_tool.py")
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f"PIL is required for this test: {exc}") from exc

    with tempfile.TemporaryDirectory() as td:
        screenshot = Path(td) / "payment_authorize_visible.png"
        image = Image.new("RGB", (1298, 1007), (18, 31, 47))
        draw = ImageDraw.Draw(image)
        draw.rectangle([966, 724, 1042, 763], fill=(92, 141, 8))
        image.save(screenshot)
        result = {
            "status": "observed",
            "action": "observe_page",
            "post_action_capture": {"screen_id": "payment_page", "screenshot_path": str(screenshot)},
        }
        paths = {
            "payment_authorization_marker": Path(td) / "missing_payment.json",
            "logout_marker": Path(td) / "missing_logout.json",
            "command_history": Path(td) / "history",
        }
        assert tool._suggested_next_tools(result, {}, paths) == ["advance_runner"]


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


def test_qqma_recharge_tool_terminal_when_ordered_categories_exhausted() -> None:
    tool = load_script("qqma_recharge_tool.py")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        event_path = root / "event.json"
        paths = {
            "status": root / "status.json",
            "purchase_plan": root / "qqma-recharge-ARMTEST_purchase_plan.json",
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
            tool._capture_result = lambda _paths: {"status": "observed", "action": "advance_runner", "post_action_capture": {"screen_id": "shop_page"}}
            tool._build_autonomous_next_command = lambda _dispatch, _paths, _last_result, _state: None
            result = tool._advance_runner_until_visual_handoff(dispatch, paths)
            report_exists = paths["intervention_report"].exists()
        finally:
            tool._capture_result = original_capture
            tool._build_autonomous_next_command = original_build

    assert result["status"] == "product_not_found"
    assert report_exists


def test_login_worker_restarts_first_category_for_second_pass_after_first_pass_exhausted() -> None:
    worker = load_repo_module("qq_agent_service/app/qqma_recharge_login_worker.py")

    class FakeRunner:
        SHOP_CATEGORY_SLOTS = [("discount", "优惠")]

        @staticmethod
        def enrich_metadata_with_ocr(metadata, **_kwargs):
            return metadata

        @staticmethod
        def infer_screen_id(metadata):
            metadata["screen_id"] = "shop_page"
            return metadata

        @staticmethod
        def category_point_from_metadata(metadata, category):
            assert category == "discount"
            return {
                "ok": True,
                "category": "discount",
                "label": "优惠",
                "relative_point": [114, 503],
                "reason": "reset first category for second pass",
            }

        @staticmethod
        def default_store_scroll_decision(metadata, wheel_delta=None):
            return {"screen_id": "shop_page", "relative_point": [727, 584], "wheel_delta": wheel_delta or -5}

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        metadata_path = root / "shop.json"
        image_path = root / "shop.png"
        image_path.write_bytes(b"placeholder")
        metadata_path.write_text(
            json.dumps({
                "screen_id": "shop_page",
                "image_path": str(image_path),
                "metadata_path": str(metadata_path),
                "shop_column": "discount",
            }),
            encoding="utf-8",
        )
        paths = {"purchase_plan": root / "qqma-recharge-ARMTEST_purchase_plan.json"}
        dispatch = {
            "task_id": "qqma-recharge-ARMTEST",
            "source_order_id": "ARMTEST",
            "target_product_name": "周年庆任务战令",
            "product_category": "discount",
            "ingame_shop_category_hint": "discount",
            "shop_category_candidates": ["discount"],
        }
        last_result = {
            "action": "scroll_store",
            "post_action_capture": {
                "metadata_path": str(metadata_path),
                "screenshot_path": str(image_path),
                "screen_id": "shop_page",
            },
        }
        state = {
            "categories_entered": ["discount"],
            "started_category_visits": {"discount": 1},
            "scrolls_by_category": {"discount": 2},
        }

        original_load_runner = worker._load_store_page_runner
        try:
            worker._load_store_page_runner = lambda: FakeRunner
            command = worker._build_autonomous_next_command(dispatch, paths, last_result, state)
        finally:
            worker._load_store_page_runner = original_load_runner

    assert command["action"] == "continue_to_shop"
    assert command["agent_decision"]["target_category"] == "discount"
    assert state["started_category_visits"]["discount"] == 2
    assert state["completed_category_visits"]["discount"] == 1
    assert state["scrolls_by_category"]["discount"] == 0


def test_qqma_recharge_tool_observes_after_unverified_live_logout() -> None:
    tool = load_script("qqma_recharge_tool.py")
    result = {
        "status": "store_page_action_executed",
        "action": "logout_account",
        "post_action_capture": {"screen_id": "unknown"},
    }
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        marker = root / "logout_marker.json"
        marker.write_text(
            json.dumps({"status": "store_page_action_executed", "action": "logout_account", "verified_logout": False}),
            encoding="utf-8",
        )
        paths = {"payment_authorization_marker": root / "missing_payment.json", "logout_marker": marker}

        assert tool._suggested_next_tools(result, {}, paths) == ["advance_runner"]


def test_qqma_recharge_tool_rejects_product_action_without_geometry() -> None:
    runner = load_repo_module("qq_agent_service/app/qqma_recharge_runner.py")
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
        {**base, "agent_decision": {"screen_id": "shop_page", "reason": "target visible"}},
        dispatch,
    )
    assert ok is False
    assert "agent_decision.relative_point or grid_json+grid_cell is required for select_product" in blockers
    assert "agent_decision.product_name or variant_label is required for select_product" in blockers
    ok, blockers, _ = runner.validate_runner_command(
        {**base, "agent_decision": {"screen_id": "shop_page", "product_name": "强化器战令", "grid_json": "/tmp/grid.json", "grid_cell": "R01C01"}},
        dispatch,
    )
    assert ok is True
    assert blockers == []


def test_qqma_recharge_tool_allows_default_logout_without_agent_decision() -> None:
    runner = load_repo_module("qq_agent_service/app/qqma_recharge_runner.py")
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


def test_qqma_recharge_tool_has_no_visual_handoff_hold_blocker() -> None:
    tool = load_script("qqma_recharge_tool.py")
    assert not hasattr(tool, "_visual_handoff_hold_blocked")
    forbidden = "pa" + "use"
    assert all(forbidden not in name for name in dir(tool))


if __name__ == "__main__":
    test_legacy_recharge_flow_is_archived()
    test_probe_accepts_win32api_for_vision_control()
    test_store_runner_does_not_treat_limited_bundle_as_left_rail_category()
    test_store_runner_left_category_order_matches_live_shop()
    test_recognizer_uses_metadata_screen_id()
    test_recognizer_uses_filename_when_metadata_absent()
    test_recognizer_excludes_gold_purchase_without_usd_anchor()
    test_recognizer_accepts_usd_cash_product_anchor()
    test_recognizer_accepts_spaced_hot_shop_heading()
    test_recognizer_does_not_treat_quantity_tokens_as_detail_page()
    test_recognizer_classifies_popup_screen_ids()
    test_recognizer_rejects_product_metadata_without_usd_anchor()
    test_recognizer_accepts_product_metadata_with_usd_anchor()
    test_grid_cell_geometry()
    test_batch_summary_flags_unknown_samples()
    test_batch_summary_ignores_grid_artifacts()
    test_batch_summary_prefers_metadata_over_matching_image()
    test_windows_bundle_contains_runbook_and_runner()
    test_login_once_detects_red_error_fields_and_login_button()
    test_login_once_detects_dark_placeholder_fields()
    test_login_once_detects_current_narrow_dark_login_controls()
    test_login_once_expands_shallow_password_detection()
    test_login_once_derives_full_fields_from_button_when_dark_bars_are_thin()
    test_login_once_derives_fields_from_button_when_password_overlaps_login_button()
    test_login_once_builds_agent_confirmed_controls_from_points()
    test_login_once_treats_post_login_popup_as_already_in_game()
    test_login_once_prefers_login_controls_over_top_left_close_like_shape()
    test_login_once_click_relative_keeps_postmessage_when_setcursorpos_fails()
    test_login_once_detects_current_server_from_bottom_login_anchor()
    test_login_once_switches_asia_to_eu_before_typing()
    test_login_once_switches_na_to_asia_with_left_drag()
    test_login_once_defaults_to_successful_wm_char_input_path()
    test_login_once_wm_char_input_is_synchronous()
    test_login_once_uses_slow_stage_settles_before_submit()
    test_login_once_timing_report_includes_detected_control_rects()
    test_login_once_writes_explicit_agent_review_packet_only_when_requested()
    test_login_once_removed_append_debug_cli_paths()
    test_store_runner_normalizes_lobby_shop_entry_to_cart_anchor()
    test_store_runner_keeps_push_panel_lobby_entry_point()
    test_store_runner_does_not_normalize_resource_plus_as_shop_cart()
    test_store_runner_rejects_top_right_cart_continue_on_shop_page()
    test_qqa_dispatch_gate_requires_exact_master_payment_confirmation()
    test_qqa_dispatch_gate_blocks_without_master_payment_confirmation()
    test_qqa_dispatch_gate_blocks_mismatched_arm_order_id()
    test_qqma_task_schema_accepts_confirmed_authorized_dispatch()
    test_qqma_task_schema_rejects_missing_payment_confirmation()
    test_qqma_task_schema_rejects_expired_order_authorization()
    test_qqma_task_schema_rejects_raw_credentials()
    test_safe_action_plan_maps_grid_cell_to_window_point()
    test_safe_action_plan_maps_relative_point_to_window_point()
    test_safe_action_plan_blocks_payment_terms()
    test_safe_action_plan_blocks_login_without_explicit_permission()
    test_safe_action_plan_allows_login_with_explicit_permission()
    test_safe_action_plan_ignores_historical_login_note_for_navigation()
    test_safe_action_plan_blocks_gold_only_product()
    test_purchase_planner_matches_usd_product_by_name_and_price()
    test_purchase_planner_product_popup_requires_order_match()
    test_purchase_planner_does_not_select_from_ocr_title_without_usd_price()
    test_store_page_runner_rejects_noisy_usd_price_ocr_tokens()
    test_store_page_runner_rejects_noisy_reward_title_usd_candidates()
    test_store_page_runner_rejects_checkout_url_usd_candidates()
    test_store_page_runner_rejects_steam_wallet_payment_text_usd_candidates()
    test_store_page_runner_rejects_short_latin_noise_usd_candidates()
    test_store_page_runner_rejects_mixed_latin_cjk_noise_usd_candidates()
    test_store_page_runner_rejects_remaining_text_usd_candidates()
    test_store_page_runner_keeps_real_action_x_title_after_noise_gate()
    test_purchase_planner_requires_exact_target_usd_price()
    test_purchase_planner_blocks_battle_pass_hard_negative_for_tank_target()
    test_purchase_planner_does_not_match_gold_candidate_for_tank_target_even_same_price()
    test_vision_calibrator_hard_gate_rejects_gold_column_source()
    test_purchase_planner_allows_battle_pass_when_order_target_is_battle_pass()
    test_purchase_planner_does_not_select_container_title_with_normalized_quantity_ocr()
    test_purchase_planner_does_not_select_container_title_keyword_without_usd_ocr()
    test_purchase_planner_does_not_select_gold_by_title_substring_without_price()
    test_purchase_planner_matches_gold_amount_with_thousands_separator_variants()
    test_purchase_planner_inspects_target_gold_card_with_purchase_page_switcher()
    test_purchase_planner_holds_gold_card_without_purchase_page_switcher_after_scan()
    test_purchase_planner_aborts_on_lucky_variant_family_entry()
    test_purchase_planner_does_not_abort_on_unrelated_lucky_family_entry()
    test_purchase_planner_requires_exact_lucky_tier_match()
    test_purchase_planner_accepts_exact_lucky_tier_match()
    test_purchase_planner_switches_shop_columns_until_match()
    test_purchase_planner_skips_league_shop_column()
    test_purchase_planner_logs_out_payment_page_without_order_authorization()
    test_purchase_planner_logs_out_payment_page_during_test_stage()
    test_purchase_planner_auto_confirms_only_with_live_final_execution()
    test_purchase_planner_rejects_payment_page_without_dual_signal()
    test_store_page_runner_allows_agent_verified_payment_override()
    test_store_page_runner_payment_confirm_overrides_weak_non_payment_screen_guess()
    test_store_page_runner_payment_override_requires_order_authorization()
    test_store_page_runner_refuses_shop_column_without_agent_decision()
    test_store_page_runner_executes_lobby_shop_agent_decision()
    test_store_page_runner_maps_agent_grid_cell_to_click_point()
    test_store_page_runner_lobby_shop_entry_is_not_double_clicked()
    test_store_page_runner_executes_shop_category_agent_decision()
    test_store_page_runner_boosts_small_scroll_steps()
    test_store_page_runner_blocks_payment_page_scroll()
    test_store_page_runner_agent_screen_overrides_weak_payment_screen_guess()
    test_store_page_runner_allows_bounded_payment_authorize_reveal()
    test_store_page_runner_payment_reveal_overrides_weak_non_payment_screen_guess()
    test_store_page_runner_clamps_large_payment_authorize_reveal()
    test_store_page_runner_allows_payment_page_manual_view_adjust()
    test_store_page_runner_blocks_large_payment_page_manual_view_adjust()
    test_store_page_runner_allows_return_to_shop_from_wrong_detail_page()
    test_store_page_runner_builds_logout_account_sequence_from_window_size()
    test_store_page_runner_logout_back_clicks_follow_screen_id_contract()
    test_store_page_runner_logout_execution_back_click_counts_by_screen_id()
    test_store_page_runner_logout_left_rail_uses_mouse_drag_before_settings_click()
    test_store_page_runner_logout_ignores_agent_settings_gear_point()
    test_store_page_runner_does_not_backtrack_when_garage_home_visible()
    test_store_page_runner_logout_from_payment_page_closes_overlay_first()
    test_store_page_runner_logout_from_cancel_modal_clicks_left_cancel_button()
    test_store_page_runner_payment_logout_waits_then_runs_game_logout_sequence()
    test_store_page_runner_forced_logout_back_precedes_left_rail_scroll()
    test_store_page_runner_fallback_lobby_logout_forces_back_before_settings()
    test_store_page_runner_forced_logout_still_scrolls_when_garage_detection_is_weak()
    test_store_page_runner_training_room_is_not_garage_home()
    test_store_page_runner_execution_point_scales_screenshot_to_window_rect()
    test_store_page_runner_execution_point_scales_real_window_capture()
    test_store_page_runner_focus_window_sets_foreground_before_return()
    test_store_page_runner_scroll_window_foregrounds_target_window()
    test_store_page_runner_logout_uses_payment_decision_when_metadata_is_weak_shop()
    test_store_page_runner_infers_steam_checkout_visual_as_payment_page()
    test_store_page_runner_selects_agent_verified_usd_product()
    test_store_page_runner_clicks_product_buy_with_agent_decision()
    test_store_page_runner_qqma_buy_overrides_weak_lobby_screen_guess()
    test_store_page_runner_snaps_product_buy_to_detected_green_button()
    test_store_page_runner_finds_generic_detail_variant_anchor()
    test_store_page_runner_selects_generic_detail_variant_command()
    test_store_page_runner_accepts_detail_variant_label_with_quantity_and_price()
    test_store_page_runner_switches_detail_purchase_page_command()
    test_qqma_runner_allows_switch_purchase_page_with_target_and_decision()
    test_store_page_runner_refuses_wrong_price_generic_detail_variant_command()
    test_store_page_runner_buys_only_selected_detail_price_not_bottom_variant_price()
    test_store_page_runner_marks_detail_remaining_zero_as_out_of_stock()
    test_store_page_runner_does_not_mark_remaining_zero_without_target_price()
    test_store_page_runner_blocks_wrong_lucky_tier_buy_decision()
    test_store_page_runner_allows_exact_lucky_tier_buy_decision()
    test_store_page_runner_selects_gold_target_card_only_for_variant_inspection()
    test_store_page_runner_allows_agent_product_name_select_before_price()
    test_store_page_runner_refuses_gold_target_card_as_buy_button()
    test_store_page_runner_allows_agent_target_match_select_before_structured_price()
    test_store_page_runner_prefers_same_title_usd_card_over_non_usd_card()
    test_store_page_runner_allows_same_title_usd_card_when_point_matches_preferred_usd()
    test_store_page_runner_refuses_select_product_with_wrong_agent_target()
    test_store_page_runner_skips_final_authorization_in_live_channel_when_requested()
    test_login_worker_blocks_finalize_without_executed_payment_marker()
    test_login_worker_payment_authorization_marker_requires_executed_confirm()
    test_login_worker_finalize_skipped_authorization_does_not_complete_order()
    test_login_worker_terminal_result_closes_intervention_report()
    test_login_worker_post_login_overlay_requests_qqma_intervention()
    test_login_worker_runs_post_login_shop_bootstrap_before_qqma_loop()
    test_login_worker_defaults_post_login_bootstrap_to_visible_shop_cart()
    test_login_worker_runs_target_category_bootstrap_after_shop_entry()
    test_autonomous_runner_scrolls_after_target_category_entry_without_visual_handoff()
    test_autonomous_runner_merges_entered_categories_from_command_history()
    test_autonomous_runner_uses_dispatch_shop_category_candidate_order()
    test_autonomous_runner_uses_state_current_category_when_metadata_lacks_selected_column()
    test_login_worker_returns_user_to_credential_collection_after_three_login_failures()
    test_login_worker_suppresses_credential_prompt_for_validation_dispatch_login_failure()
    test_strict_sku_validation_runner_declares_full_login_order()
    test_strict_sku_validation_uses_ordered_shop_category_candidates()
    test_strict_sku_validation_submits_single_runner_loop_request()
    test_strict_sku_validation_prefers_explicit_shop_category_candidates()
    test_strict_sku_validation_uses_unique_order_id_per_run()
    test_strict_sku_validation_dispatch_passes_qqma_task_schema()
    test_strict_sku_validation_treats_login_failure_as_terminal()
    test_strict_sku_validation_no_longer_owns_screen_step_candidates()
    test_strict_sku_validation_qqma_loop_does_not_emit_watchdog_runs()
    test_strict_sku_validation_prefers_payment_and_logout_markers_over_late_abort()
    test_recharge_dispatcher_has_no_intervention_prompt_submitter()
    test_recharge_dispatcher_uses_order_isolated_session()
    test_recharge_backend_uses_runner_command_contract_not_qq_chat_json()
    test_recharge_runner_command_contract_rejects_malformed_scroll_and_payment_unknown()
    test_qqma_recharge_tool_builds_dismiss_popup_safe_action_from_agent_point()
    test_qqma_recharge_tool_auto_closes_news_and_task_popup_by_screen_id()
    test_qqma_recharge_tool_accepts_metadata_json_object_for_popup_macro()
    test_login_worker_ignores_local_dispatch_override_without_explicit_env()
    test_login_worker_loads_explicit_env_dispatch_override()
    test_store_page_runner_confirms_agent_verified_payment_with_live_final_execution()
    test_store_page_runner_blocks_stale_dispatch_for_new_command_target()
    test_store_page_runner_accepts_gold_amount_separator_variant_buy_decision()
    test_store_page_runner_accepts_250_gold_promo_title_for_250_gold_target()
    test_login_worker_recovers_gold_visual_anchor_overscroll_before_switching_category()
    test_login_worker_has_no_payment_boundary_hold_adapter()
    test_qqma_recharge_watchdog_is_disabled_by_default()
    test_login_worker_generates_generic_detail_variant_command()
    test_login_worker_returns_to_shop_when_detail_has_no_usd_marker()
    test_login_worker_keeps_limited_bundle_scanning_after_first_container_scroll()
    test_login_worker_scrolls_limited_bundle_immediately_after_container_entry()
    test_store_page_runner_extracts_gold_usd_visual_anchor_from_real_6000_screenshot()
    test_store_page_runner_extracts_gold_detail_buy_button_visual_anchor_from_real_screenshot()
    test_store_page_runner_ignores_background_green_when_finding_buy_button()
    test_store_page_runner_visual_store_frame_becomes_shop_page()
    test_store_page_runner_real_shop_page_with_quantity_text_stays_shop_page()
    test_store_page_runner_normalizes_wsl_unc_capture_paths()
    test_store_page_runner_infers_spaced_hot_heading_as_shop_page()
    test_store_page_runner_locates_left_category_rail_by_weak_visual_slot()
    test_store_page_runner_visual_product_detail_becomes_product_detail_page()
    test_store_page_runner_allows_return_to_shop_from_visual_detail_without_usd_marker()
    test_store_page_runner_visual_profile_becomes_profile_page_from_real_screenshot()
    test_store_page_runner_visual_product_detail_becomes_product_detail_page_from_real_screenshot()
    test_store_page_runner_builds_default_store_scroll_decision_from_image_size()
    test_store_page_runner_agent_screen_overrides_local_screen_guess()
    test_store_page_runner_accepts_agent_screen_over_low_confidence_fallback()
    test_store_page_runner_classifies_visible_shop_before_loading_fallback()
    test_store_page_runner_uses_secondary_title_ocr_provider_for_title_roi()
    test_store_page_runner_skips_secondary_title_ocr_without_target_evidence()
    test_store_page_runner_uses_rapidocr_as_primary_words_provider()
    test_qqma_recharge_tool_uses_post_select_capture_when_available()
    test_qqma_recharge_tool_observes_after_product_selection_without_capture()
    test_qqma_recharge_tool_visual_handoff_allows_fast_advance_when_unsure()
    test_qqma_recharge_tool_disables_login_runner_tools_for_qqma()
    test_qqma_recharge_tool_routes_observed_detail_to_buy_only_after_observe()
    test_qqma_recharge_tool_routes_popup_screen_ids()
    test_qqma_recharge_tool_uses_post_action_capture_after_screen_macro_actions()
    test_qqma_recharge_tool_compacts_runner_result_for_model()
    test_qqma_recharge_tool_terminal_when_ordered_categories_exhausted()
    test_qqma_recharge_tool_retries_product_popup_with_coordinate_intervention_after_runner_failure()
    test_qqma_recharge_tool_rejects_product_action_without_geometry()
    test_qqma_recharge_tool_has_no_visual_handoff_hold_blocker()
    test_qqma_recharge_tool_allows_default_logout_without_agent_decision()
    print("OK: Steam WOTB recharge planning tools verified")
