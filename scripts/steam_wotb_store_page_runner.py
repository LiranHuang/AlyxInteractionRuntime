#!/usr/bin/env python3
"""Observe and act on WOTB store pages for QQMA runner commands.

This is the in-game-page executor for the recharge runner. It observes the
current WOTB page and executes only an agent-approved visual decision for that
exact screenshot. It never advances through shop navigation from remembered
state alone.
"""

from __future__ import annotations

import argparse
import difflib
import importlib.util
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from plugins.arsenal.qqma_recharge_post_action import (
        POST_ACTION_STABILIZE_SECONDS,
        wait_post_action_stabilize,
        wait_pre_capture_stabilize,
    )
except ModuleNotFoundError:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from plugins.arsenal.qqma_recharge_post_action import (
        POST_ACTION_STABILIZE_SECONDS,
        wait_post_action_stabilize,
        wait_pre_capture_stabilize,
    )


ROOT = Path(__file__).resolve().parents[1]
PLANNER_PATH = ROOT / "scripts/steam_wotb_purchase_planner.py"
CAPTURE_PATH = ROOT / "scripts/steam_wotb_capture_sample.py"
SAFE_ACTION_PATH = ROOT / "scripts/steam_wotb_safe_action_plan.py"
RECOGNIZER_PATH = ROOT / "scripts/steam_wotb_screen_recognizer.py"
DEFAULT_SCROLL_WHEEL_DELTA = 1800
PAYMENT_AUTHORIZE_REVEAL_WHEEL_DELTA = -480
PAYMENT_AUTHORIZE_REVEAL_WHEEL_DELTAS = (-480, -720, -960)
PAYMENT_VIEW_ADJUST_MAX_WHEEL_DELTA = 480
VIEW_ADJUST_MAX_WHEEL_DELTA = 2400
STEAM_CHECKOUT_BACK_POINT_RATIO = (0.155, 0.220)
STEAM_CHECKOUT_CLOSE_POINT_RATIO = (0.860, 0.155)
STEAM_CANCEL_TRANSACTION_BUTTON_RATIO = (0.437, 0.577)
STEAM_CHECKOUT_ESCAPE_ANCHOR_RATIO = (0.500, 0.500)
STEAM_POST_CANCEL_EXIT_TIMEOUT_SECONDS = 4.0
STEAM_POST_CANCEL_EXIT_POLL_SECONDS = 0.5
STEAM_POST_CANCEL_LOGOUT_DELAY_SECONDS = 5.0
LOGOUT_BACK_TRANSITION_TIMEOUT_SECONDS = 3.0
LOGOUT_BACK_TRANSITION_POLL_SECONDS = 0.35
POST_BUY_PAYMENT_REVEAL_DELAY_SECONDS = 3.0
POST_ACTION_OBSERVE_STABILIZE_SECONDS = POST_ACTION_STABILIZE_SECONDS
DETAIL_PURCHASE_PAGE_SWITCH_HOVER_DELAY_SECONDS = 1.2
POST_BUY_PAYMENT_REVEAL_POINT_RATIO = (0.56, 0.58)
SCROLL_CURSOR_SETTLE_SECONDS = 0.08
SCROLL_WHEEL_STEP_DELAY_SECONDS = 0.02
SCROLL_WHEEL_STEP_DELTA = 120
POST_STEAM_CLOSE_MIN_BACK_CLICKS = 2
STEAM_CANCEL_DIALOG_APPEAR_DELAY_SECONDS = 0.85
GAME_LOGOUT_GARAGE_WAIT_MAX_BACK_CLICKS = 4
GAME_LOGOUT_BACK_CAPTURE_DELAY_SECONDS = 0.75
GAME_LOGOUT_LEFT_RAIL_SCROLL_DELTA = -3600
GAME_LOGOUT_LEFT_RAIL_SCROLL_REPEATS = 2
GAME_LOGOUT_LEFT_RAIL_SCROLL_DELAY_SECONDS = 0.20
GAME_LOGOUT_SETTINGS_STABILIZE_SECONDS = POST_ACTION_OBSERVE_STABILIZE_SECONDS
GAME_LOGOUT_LEFT_RAIL_MAX_WIDTH = 1298
PRODUCT_DETAIL_BACK_POINT_RATIO = (0.076, 0.152)
PRICE_TOKEN_RE = re.compile(r"(?:US\$|\$|USD\s*)(\d+(?:\.\d{1,2})?)|(\d+(?:\.\d{1,2})?)\s*(?:USD|美元)", re.I)
GOLD_AMOUNT_TOKEN_RE = re.compile(r"(?<!\d)(\d{3,6})(?!\d)")
VARIANT_QUANTITY_TOKEN_RE = re.compile(r"^(?:x|X|×|乘|[*])\s*(\d{1,3})$")
DETAIL_PURCHASE_PAGE_SWITCH_DIRECTIONS = {"next", "previous"}
SHOP_CATEGORY_SLOTS = (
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
)
# Fallback visual centers for the left shop rail on current live UI captures.
# These are used only when dynamic rail-point detection fails.
SHOP_CATEGORY_Y_FRACTIONS = (0.238, 0.314, 0.390, 0.466, 0.542, 0.618, 0.656, 0.694, 0.770, 0.846)
SHOP_CATEGORY_X_FRACTION = 0.040
SEVEN_SLOT_SHOP_CATEGORY_SLOTS = (
    ("hot", "当红爆款"),
    ("discount", "优惠"),
    ("resource", "资源"),
    ("tank", "坦克"),
    ("gold", "金币"),
    ("premium", "高级账号"),
    ("container", "集装箱"),
)
EIGHT_SLOT_SHOP_CATEGORY_SLOTS = (
    ("hot", "当红爆款"),
    ("discount", "优惠"),
    ("single_discount", "单人优惠"),
    ("resource", "资源"),
    ("tank", "坦克"),
    ("gold", "金币"),
    ("premium", "高级账号"),
    ("container", "集装箱"),
)
NINE_SLOT_SHOP_CATEGORY_SLOTS = (
    ("hot", "当红爆款"),
    ("discount", "优惠"),
    ("single_discount", "单人优惠"),
    ("resource", "资源"),
    ("tank", "坦克"),
    ("gold", "金币"),
    ("premium", "高级账号"),
    ("container", "集装箱"),
    ("paint", "涂装"),
)
PRIMARY_SHOP_CATEGORY_SLOTS = SHOP_CATEGORY_SLOTS
VISIBLE_SHOP_CATEGORY_SLOTS_BY_COUNT = {
    7: SEVEN_SLOT_SHOP_CATEGORY_SLOTS,
    8: EIGHT_SLOT_SHOP_CATEGORY_SLOTS,
    9: NINE_SLOT_SHOP_CATEGORY_SLOTS,
    10: SHOP_CATEGORY_SLOTS,
}


def _page_type_value(payload: dict[str, Any] | None, default: str = "unknown") -> str:
    if not isinstance(payload, dict):
        return default
    page_type = str(payload.get("page_type") or "").strip()
    return page_type or default


def _normalize_page_type_owner(payload: dict[str, Any] | None, default: str = "unknown") -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    normalized = dict(payload)
    page_type = _page_type_value(normalized, default=default)
    normalized["page_type"] = page_type
    normalized.pop("screen_id", None)
    return normalized


def _set_page_type(metadata: dict[str, Any], page_type: str) -> dict[str, Any]:
    metadata["page_type"] = page_type
    page_analysis = metadata.get("page_analysis")
    if isinstance(page_analysis, dict):
        page_analysis["page_type"] = page_type
        initial = page_analysis.get("initial_judgment")
        if isinstance(initial, dict):
            initial["page_type"] = page_type
    return metadata


def qqma_owned_page_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    """Remove runner page classification while preserving observed shop evidence."""
    normalized = normalize_metadata_paths(metadata)
    normalized["page_type"] = ""
    normalized["page_type_owner"] = "qqma"
    normalized.pop("screen_inference", None)
    page_analysis = normalized.get("page_analysis")
    if isinstance(page_analysis, dict):
        page_analysis = dict(page_analysis)
        page_analysis.pop("page_type", None)
        page_analysis.pop("initial_judgment", None)
        if page_analysis:
            normalized["page_analysis"] = page_analysis
        else:
            normalized.pop("page_analysis", None)
    return normalized
SHOP_CATEGORY_RAIL_THRESHOLD_RATIO = 0.26
SHOP_CATEGORY_RAIL_SMOOTH_WINDOW = 2
SHOP_CATEGORY_RAIL_MIN_GROUP_HEIGHT = 10
SHOP_CATEGORY_ALIASES = {
    "hot": "hot",
    "当红爆款": "hot",
    "discount": "discount",
    "优惠": "discount",
    "offer": "discount",
    "offers": "discount",
    "single_discount": "single_discount",
    "single_offer": "single_discount",
    "solo_discount": "single_discount",
    "单人优惠": "single_discount",
    "push": "push",
    "推送": "push",
    "resource": "resource",
    "resources": "resource",
    "资源": "resource",
    "tank": "tank",
    "tanks": "tank",
    "坦克": "tank",
    "gold": "gold",
    "金币": "gold",
    "esports": "esports",
    "esport": "esports",
    "e_sports": "esports",
    "电竞": "esports",
    "premium": "premium",
    "premium_account": "premium",
    "高级账号": "premium",
    "container": "container",
    "containers": "container",
    "集装箱": "container",
    "paint": "paint",
    "style": "paint",
    "appearance": "paint",
    "camo": "paint",
    "camouflage": "paint",
    "涂装": "paint",
}
SECONDARY_TITLE_OCR_PROVIDER_ENV = "WOTB_RECHARGE_SECONDARY_TITLE_OCR_PROVIDER"
_SECONDARY_TITLE_OCR_ENGINE: Any | None = None
_SECONDARY_TITLE_OCR_UNAVAILABLE: set[str] = set()
_SECONDARY_TITLE_OCR_FAILURES: dict[str, str] = {}
LUCKY_VARIANT_RANKS = ("VIII", "VII", "VI", "V")
UNICODE_ROMAN_MAP = str.maketrans({
    "Ⅴ": "V",
    "Ⅵ": "VI",
    "Ⅶ": "VII",
    "Ⅷ": "VIII",
    "ⅴ": "V",
    "ⅵ": "VI",
    "ⅶ": "VII",
    "ⅷ": "VIII",
})
STRICT_USD_PRICE_RE = re.compile(
    r"(?<![\d.])(?:US\$|\$|USD\s+)\s*(\d{1,3}\.\d{2})(?![\d.])|(?<![\d.])(\d{1,3}\.\d{2})\s*(?:USD|美元)(?![\d.])",
    re.I,
)
SHOP_TITLE_NOISE_TERMS = {
    "保底",
    "奖励",
    "包含",
    "可能",
    "剩余",
    "直下",
    "下",
    "可",
    "能",
    "reward",
    "rewards",
    "guaranteed",
    "remaining",
    "支付",
    "付款",
    "钱包",
    "方式",
    "payment",
    "wallet",
}
SHOP_TITLE_FORBIDDEN_TERMS = {
    "http",
    "https",
    "checkout",
    "steampowered",
    "approvetxn",
    "returnurl",
    "steam钱包",
    "steam wallet",
    "payment method",
    "保底",
    "奖励",
    "剩余",
    "remaining",
    "支付",
    "付款",
    "钱包",
}


@dataclass
class StorePageAction:
    ok: bool
    action: str
    page_type: str
    flow_state: dict[str, Any]
    metadata_path: str | None
    screenshot_path: str | None
    selected_column: str | None = None
    relative_point: list[int] | None = None
    absolute_point: list[int] | None = None
    wheel_delta: int | None = None
    scroll_method: str | None = None
    requires_post_action_screenshot: bool = True
    executed: bool = False
    blockers: list[str] = field(default_factory=list)
    terminal_marker: str | None = None
    marker_report: dict[str, Any] | None = None
    observed_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"script module not found: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _load_capture_sample_module():
    return load_module(CAPTURE_PATH, "steam_wotb_capture_sample_for_store_page_runner")


def load_json(path: Path) -> dict[str, Any]:
    return normalize_metadata_paths(json.loads(path.read_text(encoding="utf-8")))


def _grid_cell_spec_parts(grid_cell: object) -> tuple[str, int | None]:
    raw = str(grid_cell or "").strip().upper()
    if not raw:
        return "", None
    base, sep, suffix = raw.partition(":")
    match = re.fullmatch(r"R(\d{1,2})C(\d{1,2})", base)
    if match:
        base = f"R{int(match.group(1)):02d}C{int(match.group(2)):02d}"
    if not sep:
        return base, None
    try:
        quadrant = int(suffix)
    except ValueError:
        return base, 0
    if quadrant not in {1, 2, 3, 4}:
        return base, 0
    return base, quadrant


def _grid_cell_point(cell: dict[str, Any], quadrant: int | None) -> list[int] | None:
    if quadrant is None:
        center = cell.get("center")
        if isinstance(center, list) and len(center) == 2:
            return [int(center[0]), int(center[1])]
        return None
    if quadrant not in {1, 2, 3, 4}:
        return None
    rect = cell.get("rect")
    if not isinstance(rect, list) or len(rect) != 4:
        return None
    left, top, width, height = (float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3]))
    x_factor = 0.25 if quadrant in {1, 3} else 0.75
    y_factor = 0.25 if quadrant in {1, 2} else 0.75
    return [round(left + width * x_factor), round(top + height * y_factor)]


def grid_cell_relative_point(grid_json: object, grid_cell: object) -> list[int] | None:
    grid_path = local_artifact_path(str(grid_json or "")) or Path(str(grid_json or "").strip())
    target_cell, quadrant = _grid_cell_spec_parts(grid_cell)
    if not target_cell or not grid_path.exists():
        return None
    try:
        grid = load_json(grid_path)
    except Exception:
        return None
    raw_offset = grid.get("coordinate_origin_offset") if isinstance(grid, dict) else None
    origin_offset = [0, 0]
    if isinstance(raw_offset, list) and len(raw_offset) == 2:
        try:
            origin_offset = [max(0, int(raw_offset[0])), max(0, int(raw_offset[1]))]
        except (TypeError, ValueError):
            origin_offset = [0, 0]
    for cell in grid.get("cells") or []:
        if not isinstance(cell, dict):
            continue
        if str(cell.get("id") or "").strip().upper() != target_cell:
            continue
        point = _grid_cell_point(cell, quadrant)
        if not point:
            return None
        return [int(origin_offset[0]) + int(point[0]), int(origin_offset[1]) + int(point[1])]
    return None


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def local_artifact_path(value: str | None) -> Path | None:
    if not value:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    normalized = raw.replace("\\", "/")
    if platform.system().lower() == "windows":
        return Path(raw)
    for prefix in ("//wsl.localhost/", "//wsl$/"):
        if not normalized.lower().startswith(prefix):
            continue
        rest = normalized[len(prefix):]
        if "/" not in rest:
            return None
        _, linux_path = rest.split("/", 1)
        if not linux_path.startswith("/"):
            linux_path = "/" + linux_path
        return Path(linux_path)
    return Path(normalized)


def normalize_metadata_paths(metadata: dict[str, Any]) -> dict[str, Any]:
    normalized = _normalize_page_type_owner(metadata)
    if platform.system().lower() == "windows":
        for key in ("image_path", "metadata_path", "screenshot_path"):
            windows_value = normalized.get(f"windows_{key}")
            if isinstance(windows_value, str) and windows_value.strip():
                normalized[key] = windows_value
        return normalized
    for key in ("image_path", "metadata_path", "screenshot_path"):
        value = normalized.get(key)
        if not isinstance(value, str):
            continue
        local_path = local_artifact_path(value)
        if local_path is None:
            continue
        local_value = str(local_path)
        if local_value == value:
            continue
        normalized[f"windows_{key}"] = value
        normalized[key] = local_value
    return normalized


def enable_dpi_awareness() -> None:
    if platform.system().lower() != "windows":
        return
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            import ctypes

            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            return


def configure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def image_size(path: str | None) -> tuple[int, int] | None:
    if not path:
        return None
    try:
        from PIL import Image

        with Image.open(path) as image:
            return int(image.width), int(image.height)
    except Exception:
        return None


def top_left_close_x_point(image_path: str | None) -> list[int] | None:
    if not image_path:
        return None
    try:
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
        width, height = image.size
        crop = image.crop((0, 0, min(width, 280), min(height, 320)))
        bright: set[tuple[int, int]] = set()
        for y in range(crop.height):
            for x in range(crop.width):
                red, green, blue = crop.getpixel((x, y))
                if red >= 200 and green >= 200 and blue >= 200 and max(red, green, blue) - min(red, green, blue) <= 45:
                    bright.add((x, y))
        if len(bright) < 25:
            return None
        best_point: list[int] | None = None
        best_score = 0
        visited: set[tuple[int, int]] = set()
        for start in bright:
            if start in visited:
                continue
            stack = [start]
            visited.add(start)
            pixels: list[tuple[int, int]] = []
            while stack:
                x, y = stack.pop()
                pixels.append((x, y))
                for next_x in (x - 1, x, x + 1):
                    for next_y in (y - 1, y, y + 1):
                        if next_x == x and next_y == y:
                            continue
                        point = (next_x, next_y)
                        if point in bright and point not in visited:
                            visited.add(point)
                            stack.append(point)

            if len(pixels) < 45:
                continue
            min_x = min(x for x, _y in pixels)
            max_x = max(x for x, _y in pixels)
            min_y = min(y for _x, y in pixels)
            max_y = max(y for _x, y in pixels)
            box_width = max_x - min_x + 1
            box_height = max_y - min_y + 1
            if not (18 <= box_width <= 70 and 18 <= box_height <= 70):
                continue
            aspect = box_width / max(1, box_height)
            if not (0.55 <= aspect <= 1.45):
                continue
            fill_ratio = len(pixels) / max(1, box_width * box_height)
            if not (0.10 <= fill_ratio <= 0.55):
                continue
            center_x = round((min_x + max_x) / 2)
            center_y = round((min_y + max_y) / 2)
            if not (25 <= center_x <= min(190, crop.width - 1) and 25 <= center_y <= min(260, crop.height - 1)):
                continue

            diag_a_arms = [0, 0]
            diag_b_arms = [0, 0]
            for x, y in pixels:
                dx = x - center_x
                dy = y - center_y
                if abs(dx) < 4 and abs(dy) < 4:
                    continue
                if abs(dx - dy) <= 5:
                    if dx < -4 and dy < -4:
                        diag_a_arms[0] += 1
                    elif dx > 4 and dy > 4:
                        diag_a_arms[1] += 1
                if abs(dx + dy) <= 5:
                    if dx < -4 and dy > 4:
                        diag_b_arms[0] += 1
                    elif dx > 4 and dy < -4:
                        diag_b_arms[1] += 1
            arm_score = min(diag_a_arms + diag_b_arms)
            if arm_score < 6:
                continue
            score = arm_score * 1000 + len(pixels)
            if score > best_score:
                best_score = score
                best_point = [center_x, center_y]
        return best_point
    except Exception:
        return None


def has_left_category_rail(image_path: str | None) -> bool:
    if not image_path:
        return False
    try:
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
        width, height = image.size
        crop = image.crop((0, round(height * 0.12), round(width * 0.15), round(height * 0.96)))
        rows: list[int] = []
        for y in range(crop.height):
            bright = 0
            red_badge = 0
            for x in range(crop.width):
                red, green, blue = crop.getpixel((x, y))
                if red + green + blue > 520:
                    bright += 1
                if red > 170 and green < 95 and blue < 95:
                    red_badge += 1
            if bright > max(6, crop.width * 0.06) or red_badge > max(5, crop.width * 0.04):
                rows.append(y)
        clusters = 0
        last = -99
        for y in rows:
            if y - last > 3:
                clusters += 1
            last = y
        return clusters >= 5
    except Exception:
        return False


def looks_like_store_frame(image_path: str | None) -> bool:
    if not image_path:
        return False
    return has_left_category_rail(image_path)


def looks_like_steam_checkout_frame(image_path: str | None) -> bool:
    if not image_path:
        return False
    try:
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
        width, height = image.size
        if width < 500 or height < 400:
            return False
        browser_bar = image.crop((round(width * 0.12), round(height * 0.16), round(width * 0.88), round(height * 0.28)))
        content = image.crop((round(width * 0.13), round(height * 0.24), round(width * 0.88), round(height * 0.88)))
        toolbar_pixels = 0
        steam_blue_pixels = 0
        dark_panel_pixels = 0
        for red, green, blue in browser_bar.getdata():
            if 22 <= red <= 75 and 26 <= green <= 85 and 34 <= blue <= 95 and blue >= red:
                toolbar_pixels += 1
        for red, green, blue in content.getdata():
            if blue >= red + 18 and green >= red + 5 and 35 <= blue <= 105 and 20 <= green <= 90:
                steam_blue_pixels += 1
            if red < 38 and green < 50 and 45 <= blue <= 85:
                dark_panel_pixels += 1
        toolbar_area = browser_bar.width * browser_bar.height
        content_area = content.width * content.height
        return (
            toolbar_pixels > toolbar_area * 0.30
            and steam_blue_pixels > content_area * 0.10
            and dark_panel_pixels > content_area * 0.08
        )
    except Exception:
        return False


def looks_like_product_detail_frame(image_path: str | None) -> bool:
    if not image_path:
        return False
    try:
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
        width, height = image.size
        if width < 500 or height < 400:
            return False
        buy_band = image.crop((round(width * 0.70), round(height * 0.78), round(width * 0.94), round(height * 0.92)))
        bottom_action_band = image.crop((round(width * 0.25), round(height * 0.77), round(width * 0.92), round(height * 0.91)))
        right_panel = image.crop((round(width * 0.53), round(height * 0.10), round(width * 0.97), round(height * 0.90)))
        dark_panel = 0
        green_button = 0
        for red, green, blue in buy_band.getdata():
            if red < 35 and green < 35 and blue < 35:
                dark_panel += 1
            if green > 120 and red < 90 and blue < 90:
                green_button += 1
        area = buy_band.width * buy_band.height
        if dark_panel > area * 0.35 and green_button > area * 0.08:
            return True
        bottom_area = bottom_action_band.width * bottom_action_band.height
        bottom_green = 0
        bottom_dark = 0
        bottom_bright = 0
        for red, green, blue in bottom_action_band.getdata():
            if green > 120 and red < 120 and blue < 120:
                bottom_green += 1
            if red < 35 and green < 35 and blue < 35:
                bottom_dark += 1
            if red > 180 and green > 180 and blue > 180:
                bottom_bright += 1
        panel_area = right_panel.width * right_panel.height
        panel_dark = sum(1 for red, green, blue in right_panel.getdata() if red < 35 and green < 35 and blue < 35)
        if (
            panel_dark > panel_area * 0.55
            and bottom_dark > bottom_area * 0.45
            and bottom_green > bottom_area * 0.05
            and bottom_bright > bottom_area * 0.08
        ):
            return True
        return (
            panel_dark > panel_area * 0.60
            and dark_panel > area * 0.75
            and green_button > area * 0.04
            and bottom_dark > bottom_area * 0.80
            and (bottom_green > bottom_area * 0.008 or bottom_bright > bottom_area * 0.003)
        )
    except Exception:
        return False


def news_popup_green_cta_point(image_path: str | None) -> list[int] | None:
    if not image_path:
        return None
    try:
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
    except Exception:
        return None
    width, height = image.size
    left = round(width * 0.64)
    right = width
    top = round(height * 0.74)
    bottom = height
    crop = image.crop((left, top, right, bottom))
    if crop.width <= 0 or crop.height <= 0:
        return None

    mask = [
        [
            red <= 120 and blue <= 120 and green >= 105 and green >= red + 25 and green >= blue + 20
            for red, green, blue in (crop.getpixel((x, y)) for x in range(crop.width))
        ]
        for y in range(crop.height)
    ]
    visited = [[False] * crop.width for _ in range(crop.height)]
    min_area = max(1600, round(width * height * 0.003))
    best_point: list[int] | None = None
    best_area = 0

    for start_y in range(crop.height):
        for start_x in range(crop.width):
            if not mask[start_y][start_x] or visited[start_y][start_x]:
                continue
            stack = [(start_x, start_y)]
            visited[start_y][start_x] = True
            area = 0
            min_x = max_x = start_x
            min_y = max_y = start_y
            while stack:
                x, y = stack.pop()
                area += 1
                min_x = min(min_x, x)
                max_x = max(max_x, x)
                min_y = min(min_y, y)
                max_y = max(max_y, y)
                for next_x, next_y in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                    if 0 <= next_x < crop.width and 0 <= next_y < crop.height and mask[next_y][next_x] and not visited[next_y][next_x]:
                        visited[next_y][next_x] = True
                        stack.append((next_x, next_y))
            box_width = max_x - min_x + 1
            box_height = max_y - min_y + 1
            fill_ratio = area / max(1, box_width * box_height)
            center_x = left + round((min_x + max_x) / 2)
            center_y = top + round((min_y + max_y) / 2)
            if area < min_area:
                continue
            if not (round(width * 0.10) <= box_width <= round(width * 0.28)):
                continue
            if not (round(height * 0.035) <= box_height <= round(height * 0.12)):
                continue
            if fill_ratio < 0.80:
                continue
            if center_x < round(width * 0.76) or center_y < round(height * 0.82):
                continue
            if area > best_area:
                best_area = area
                best_point = [center_x, center_y]
    return best_point


def has_news_popup_promo_text(image_path: str | None) -> bool:
    if not image_path:
        return False
    try:
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
        width, height = image.size
        crop = image.crop((round(width * 0.03), round(height * 0.64), round(width * 0.62), round(height * 0.96)))
        bright = 0
        warm = 0
        area = crop.width * crop.height
        for red, green, blue in crop.getdata():
            if red >= 185 and green >= 185 and blue >= 185:
                bright += 1
            if red >= 170 and 110 <= green <= 210 and blue <= 120:
                warm += 1
        return bright > area * 0.02 and warm > area * 0.003
    except Exception:
        return False


def looks_like_product_offer_frame(image_path: str | None) -> bool:
    if not image_path:
        return False
    if has_left_category_rail(image_path) or looks_like_steam_checkout_frame(image_path) or looks_like_product_detail_frame(image_path):
        return False
    if looks_like_login_frame(image_path) or looks_like_lobby_frame(image_path) or training_room_visible(image_path):
        return False
    close_point = top_left_close_x_point(image_path)
    cta_point = green_product_buy_button_point(image_path) or news_popup_green_cta_point(image_path)
    if close_point is None or cta_point is None:
        return False
    if has_news_popup_pagination_dots(image_path):
        return False
    return has_news_popup_promo_text(image_path)


def center_green_confirm_popup_point(image_path: str | None) -> list[int] | None:
    if not image_path:
        return None
    try:
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
    except Exception:
        return None
    width, height = image.size
    left = round(width * 0.20)
    right = round(width * 0.80)
    top = round(height * 0.52)
    bottom = round(height * 0.88)
    crop = image.crop((left, top, right, bottom))
    if crop.width <= 0 or crop.height <= 0:
        return None
    mask = [
        [
            red <= 120 and blue <= 105 and green >= 110 and green >= red + 25 and green >= blue + 25
            for red, green, blue in (crop.getpixel((x, y)) for x in range(crop.width))
        ]
        for y in range(crop.height)
    ]
    visited = [[False] * crop.width for _ in range(crop.height)]
    min_area = max(1200, round(width * height * 0.002))
    best_point: list[int] | None = None
    best_area = 0
    for start_y in range(crop.height):
        for start_x in range(crop.width):
            if not mask[start_y][start_x] or visited[start_y][start_x]:
                continue
            stack = [(start_x, start_y)]
            visited[start_y][start_x] = True
            area = 0
            min_x = max_x = start_x
            min_y = max_y = start_y
            while stack:
                x, y = stack.pop()
                area += 1
                min_x = min(min_x, x)
                max_x = max(max_x, x)
                min_y = min(min_y, y)
                max_y = max(max_y, y)
                for next_x, next_y in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                    if 0 <= next_x < crop.width and 0 <= next_y < crop.height and mask[next_y][next_x] and not visited[next_y][next_x]:
                        visited[next_y][next_x] = True
                        stack.append((next_x, next_y))
            box_width = max_x - min_x + 1
            box_height = max_y - min_y + 1
            fill_ratio = area / max(1, box_width * box_height)
            center_x = left + round((min_x + max_x) / 2)
            center_y = top + round((min_y + max_y) / 2)
            if area < min_area:
                continue
            if not (round(width * 0.10) <= box_width <= round(width * 0.32)):
                continue
            if not (round(height * 0.03) <= box_height <= round(height * 0.14)):
                continue
            if fill_ratio < 0.60:
                continue
            if not (round(width * 0.32) <= center_x <= round(width * 0.68)):
                continue
            if not (round(height * 0.58) <= center_y <= round(height * 0.86)):
                continue
            if area > best_area:
                best_area = area
                best_point = [center_x, center_y]
    return best_point


def looks_like_green_confirm_popup_frame(image_path: str | None) -> bool:
    if not image_path:
        return False
    try:
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
    except Exception:
        return False
    width, height = image.size
    if width < 500 or height < 400:
        return False
    if has_left_category_rail(image_path) or looks_like_steam_checkout_frame(image_path) or looks_like_product_detail_frame(image_path):
        return False
    if looks_like_login_frame(image_path) or training_room_visible(image_path):
        return False
    confirm_point = center_green_confirm_popup_point(image_path)
    if confirm_point is None:
        return False
    body = image.crop((0, round(height * 0.08), width, round(height * 0.94)))
    body_area = body.width * body.height
    body_dark = sum(1 for red, green, blue in body.getdata() if red < 75 and green < 75 and blue < 75)
    return body_dark > body_area * 0.32


def popup_dismiss_relative_point(metadata: dict[str, Any]) -> list[int] | None:
    image_path = str(metadata.get("image_path") or "")
    page_type = _page_type_value(metadata, default="").strip()
    if page_type == "task_popup":
        point = center_green_confirm_popup_point(image_path)
        if point is not None:
            return point
    point = top_left_close_x_point(image_path)
    if point is not None:
        return point
    if page_type == "news_popup":
        return news_popup_green_cta_point(image_path)
    return None


def visible_top_left_close_x_point(metadata: dict[str, Any]) -> list[int] | None:
    return top_left_close_x_point(str(metadata.get("image_path") or ""))


def metadata_has_post_purchase_reward_text(metadata: dict[str, Any]) -> bool:
    text = " ".join(
        str(metadata.get(key) or "")
        for key in ("ocr_text", "text", "screen_text", "note", "product_name", "price_text")
    )
    compact = re.sub(r"\s+", "", text)
    return (
        ("恭喜" in compact or "已获得" in compact)
        and ("收藏坦克" in compact or "已获得收藏坦克" in compact)
        and ("确认" in compact or "确认!" in compact or "确认！" in compact)
    )


def post_purchase_reward_confirm_relative_point(metadata: dict[str, Any]) -> list[int] | None:
    if not metadata_has_post_purchase_reward_text(metadata):
        return None
    point = center_green_confirm_popup_point(str(metadata.get("image_path") or ""))
    if point is None:
        return None
    return point


def has_news_popup_pagination_dots(image_path: str | None) -> bool:
    if not image_path:
        return False
    try:
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
        width, height = image.size
        crop = image.crop((round(width * 0.12), round(height * 0.88), round(width * 0.48), round(height * 0.98)))
        mask = set()
        for y in range(crop.height):
            for x in range(crop.width):
                red, green, blue = crop.getpixel((x, y))
                if red >= 215 and green >= 215 and blue >= 215 and max(red, green, blue) - min(red, green, blue) <= 35:
                    mask.add((x, y))
        if len(mask) < 20:
            return False
        components = 0
        while mask:
            start = mask.pop()
            stack = [start]
            count = 1
            min_x = max_x = start[0]
            min_y = max_y = start[1]
            while stack:
                x, y = stack.pop()
                min_x = min(min_x, x)
                max_x = max(max_x, x)
                min_y = min(min_y, y)
                max_y = max(max_y, y)
                for next_x, next_y in (
                    (x - 1, y),
                    (x + 1, y),
                    (x, y - 1),
                    (x, y + 1),
                    (x - 1, y - 1),
                    (x + 1, y - 1),
                    (x - 1, y + 1),
                    (x + 1, y + 1),
                ):
                    if (next_x, next_y) not in mask:
                        continue
                    mask.remove((next_x, next_y))
                    stack.append((next_x, next_y))
                    count += 1
            if 10 <= count <= 220 and max_x - min_x <= 22 and max_y - min_y <= 22:
                components += 1
                if components >= 2:
                    return True
        return False
    except Exception:
        return False


def looks_like_news_popup_frame(image_path: str | None) -> bool:
    if not image_path:
        return False
    if has_left_category_rail(image_path) or looks_like_steam_checkout_frame(image_path) or looks_like_product_detail_frame(image_path):
        return False
    if looks_like_login_frame(image_path) or looks_like_lobby_frame(image_path) or training_room_visible(image_path):
        return False
    return (
        top_left_close_x_point(image_path) is not None
        and news_popup_green_cta_point(image_path) is not None
        and has_news_popup_promo_text(image_path)
        and has_news_popup_pagination_dots(image_path)
    )


def looks_like_profile_frame(image_path: str | None) -> bool:
    if not image_path:
        return False
    try:
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
        width, height = image.size
        if width < 500 or height < 400:
            return False
        if has_left_category_rail(image_path) or looks_like_product_detail_frame(image_path) or looks_like_store_frame(image_path):
            return False
        header = image.crop((0, 0, width, round(height * 0.12)))
        profile_header = image.crop((round(width * 0.12), round(height * 0.20), round(width * 0.62), round(height * 0.38)))
        stats_band = image.crop((round(width * 0.12), round(height * 0.54), round(width * 0.95), round(height * 0.84)))
        dark_header = sum(1 for red, green, blue in header.getdata() if red < 55 and green < 55 and blue < 55)
        header_bright = sum(1 for red, green, blue in header.getdata() if red > 180 and green > 180 and blue > 180)
        profile_bright = sum(1 for red, green, blue in profile_header.getdata() if red > 180 and green > 180 and blue > 180)
        profile_orange = sum(1 for red, green, blue in profile_header.getdata() if red > 180 and 70 < green < 180 and blue < 100)
        stats_bright = sum(1 for red, green, blue in stats_band.getdata() if red > 180 and green > 180 and blue > 180)
        stats_dark = sum(1 for red, green, blue in stats_band.getdata() if red < 45 and green < 45 and blue < 45)
        header_area = header.width * header.height
        profile_area = profile_header.width * profile_header.height
        stats_area = stats_band.width * stats_band.height
        return (
            dark_header > header_area * 0.45
            and header_bright > header_area * 0.20
            and profile_bright > profile_area * 0.04
            and profile_orange > profile_area * 0.004
            and stats_bright > stats_area * 0.015
            and stats_dark < stats_area * 0.55
        )
    except Exception:
        return False


def looks_like_login_frame(image_path: str | None) -> bool:
    if not image_path:
        return False
    try:
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
        width, height = image.size
        if width < 500 or height < 400:
            return False
        if has_left_category_rail(image_path) or looks_like_product_detail_frame(image_path) or looks_like_store_frame(image_path):
            return False
        center_panel = image.crop((round(width * 0.28), round(height * 0.38), round(width * 0.72), round(height * 0.66)))
        bottom_status = image.crop((round(width * 0.38), round(height * 0.88), round(width * 0.72), round(height * 0.98)))
        panel_area = center_panel.width * center_panel.height
        status_area = bottom_status.width * bottom_status.height
        dark_pixels = 0
        green_pixels = 0
        bright_pixels = 0
        for red, green, blue in center_panel.getdata():
            if red < 55 and green < 55 and blue < 55:
                dark_pixels += 1
            if green > 105 and red < 90 and blue < 80 and green > red + 35 and green > blue + 35:
                green_pixels += 1
            if red > 175 and green > 175 and blue > 175:
                bright_pixels += 1
        status_bright = sum(1 for red, green, blue in bottom_status.getdata() if red > 165 and green > 120 and blue < 90)
        return (
            dark_pixels > panel_area * 0.12
            and green_pixels > panel_area * 0.045
            and bright_pixels > panel_area * 0.003
            and status_bright > status_area * 0.002
        )
    except Exception:
        return False


def looks_like_loading_frame(image_path: str | None) -> bool:
    if not image_path:
        return False
    try:
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
        width, height = image.size
        if width < 500 or height < 400:
            return False
        emblem = image.crop((round(width * 0.47), round(height * 0.46), round(width * 0.53), round(height * 0.56)))
        emblem_area = emblem.width * emblem.height
        emblem_dark = 0
        emblem_gold = 0
        emblem_bright = 0
        for red, green, blue in emblem.getdata():
            if red < 35 and green < 35 and blue < 35:
                emblem_dark += 1
            if red > 150 and 80 < green < 185 and blue < 75:
                emblem_gold += 1
            if red + green + blue > 540:
                emblem_bright += 1
        if (
            emblem_dark > emblem_area * 0.07
            and emblem_dark < emblem_area * 0.25
            and emblem_gold > emblem_area * 0.004
            and emblem_gold < emblem_area * 0.05
            and emblem_bright < emblem_area * 0.10
            and not looks_like_steam_checkout_frame(image_path)
            and not looks_like_product_detail_frame(image_path)
        ):
            return True
        if looks_like_store_frame(image_path):
            return False
        center = image.crop((round(width * 0.38), round(height * 0.42), round(width * 0.62), round(height * 0.62)))
        body = image.crop((0, round(height * 0.12), width, round(height * 0.90)))
        center_area = center.width * center.height
        body_area = body.width * body.height
        center_bright = 0
        center_green = 0
        center_orange = 0
        body_dark = 0
        for red, green, blue in center.getdata():
            if red + green + blue > 540:
                center_bright += 1
            if green > 105 and red < 90 and blue < 80:
                center_green += 1
            if red > 190 and 75 < green < 190 and blue < 90:
                center_orange += 1
        for red, green, blue in body.getdata():
            if red < 65 and green < 65 and blue < 65:
                body_dark += 1
        return (
            center_bright > center_area * 0.06
            and center_green < center_area * 0.01
            and center_orange < center_area * 0.02
            and body_dark > body_area * 0.28
            and not looks_like_steam_checkout_frame(image_path)
            and not looks_like_product_detail_frame(image_path)
        )
    except Exception:
        return False


def looks_like_lobby_frame(image_path: str | None) -> bool:
    if not image_path:
        return False
    try:
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
        width, height = image.size
        if width < 500 or height < 400:
            return False
        battle_panel = image.crop((round(width * 0.40), round(height * 0.10), round(width * 0.68), round(height * 0.23)))
        left_rail = image.crop((0, round(height * 0.12), round(width * 0.10), round(height * 0.96)))
        bottom_carousel = image.crop((round(width * 0.08), round(height * 0.84), round(width * 0.98), height))
        battle_area = battle_panel.width * battle_panel.height
        left_area = left_rail.width * left_rail.height
        bottom_area = bottom_carousel.width * bottom_carousel.height
        battle_orange = 0
        battle_red = 0
        left_gray = 0
        left_bright = 0
        bottom_dark = 0
        bottom_gray = 0
        for red, green, blue in battle_panel.getdata():
            if red > 190 and 75 < green < 190 and blue < 90:
                battle_orange += 1
            if red > 180 and green < 95 and blue < 95:
                battle_red += 1
        for red, green, blue in left_rail.getdata():
            if abs(red - green) < 25 and abs(green - blue) < 25 and 80 < red < 190:
                left_gray += 1
            if red + green + blue > 540:
                left_bright += 1
        for red, green, blue in bottom_carousel.getdata():
            if red < 45 and green < 45 and blue < 45:
                bottom_dark += 1
            if abs(red - green) < 25 and abs(green - blue) < 25 and 80 < red < 190:
                bottom_gray += 1
        return (
            battle_orange > battle_area * 0.18
            and battle_red > battle_area * 0.04
            and left_gray > left_area * 0.20
            and left_bright > left_area * 0.05
            and bottom_dark > bottom_area * 0.12
            and bottom_gray > bottom_area * 0.06
        )
    except Exception:
        return False


def green_product_buy_button_point(image_path: str | None) -> list[int] | None:
    if not image_path:
        return None
    try:
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
        width, height = image.size
        left = round(width * 0.64)
        top = round(height * 0.72)
        crop = image.crop((left, top, width, height))
        mask: set[tuple[int, int]] = set()
        for y in range(crop.height):
            for x in range(crop.width):
                red, green, blue = crop.getpixel((x, y))
                if green > 115 and red < 105 and blue < 105 and green > red + 35 and green > blue + 35:
                    mask.add((x, y))
        if len(mask) < 250:
            return None

        components: list[tuple[int, int, int, int, int]] = []
        while mask:
            start = mask.pop()
            stack = [start]
            xs = [start[0]]
            ys = [start[1]]
            count = 1
            while stack:
                x, y = stack.pop()
                for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                    if (nx, ny) not in mask:
                        continue
                    mask.remove((nx, ny))
                    stack.append((nx, ny))
                    xs.append(nx)
                    ys.append(ny)
                    count += 1
            min_x = min(xs) + left
            max_x = max(xs) + left
            min_y = min(ys) + top
            max_y = max(ys) + top
            components.append((count, min_x, min_y, max_x, max_y))

        valid = [
            item
            for item in components
            if item[3] - item[1] >= width * 0.08
            and item[4] - item[2] >= height * 0.035
            and item[2] < height * 0.93
        ]
        if not valid:
            return None
        _count, min_x, min_y, max_x, max_y = max(valid, key=lambda item: item[0])
        return [round((min_x + max_x) / 2), round((min_y + max_y) / 2)]
    except Exception:
        return None


def detail_purchase_page_switch_point(image_path: str | None, direction: str = "next") -> list[int] | None:
    """Return the bottom detail-page purchase-mode switch control point."""
    if not image_path or direction not in DETAIL_PURCHASE_PAGE_SWITCH_DIRECTIONS:
        return None
    if not looks_like_product_detail_frame(image_path):
        return None
    size = image_size(image_path)
    if not size:
        return None
    width, height = size
    buy_point = green_product_buy_button_point(image_path)
    switch_y = buy_point[1] if isinstance(buy_point, list) and len(buy_point) == 2 else round(height * 0.892)
    if direction == "previous":
        return [round(width * 0.165), switch_y]
    return [round(width * 0.457), switch_y]


def normalize_shop_category(value: object) -> str:
    text = str(value or "").strip()
    return SHOP_CATEGORY_ALIASES.get(text, SHOP_CATEGORY_ALIASES.get(text.lower(), text))


def category_slot_index(category: object, visible_slots: tuple[tuple[str, str], ...] | None = None) -> int | None:
    normalized = normalize_shop_category(category)
    slots = visible_slots or PRIMARY_SHOP_CATEGORY_SLOTS
    for index, (key, label) in enumerate(slots):
        if normalized in {key, label}:
            return index
    return None


def consolidate_shop_category_rail_points(points: list[list[int]]) -> list[list[int]]:
    if len(points) < 2:
        return points
    sorted_points = sorted(
        ([int(point[0]), int(point[1])] for point in points if isinstance(point, list) and len(point) == 2),
        key=lambda point: point[1],
    )
    if len(sorted_points) < 2:
        return sorted_points
    gaps = [sorted_points[idx + 1][1] - sorted_points[idx][1] for idx in range(len(sorted_points) - 1)]
    large_gaps = [gap for gap in gaps if gap >= 36]
    if large_gaps:
        min_slot_gap = max(34, int(min(large_gaps) * 0.5))
    else:
        min_slot_gap = 34
    merged: list[list[int]] = []
    current_cluster: list[list[int]] = [sorted_points[0]]
    for point in sorted_points[1:]:
        if point[1] - current_cluster[-1][1] < min_slot_gap:
            current_cluster.append(point)
            continue
        merged.append(
            [
                round(sum(item[0] for item in current_cluster) / len(current_cluster)),
                round(sum(item[1] for item in current_cluster) / len(current_cluster)),
            ]
        )
        current_cluster = [point]
    merged.append(
        [
            round(sum(item[0] for item in current_cluster) / len(current_cluster)),
            round(sum(item[1] for item in current_cluster) / len(current_cluster)),
        ]
    )
    return merged


def _smooth_shop_category_row_counts(counts: list[int], radius: int = SHOP_CATEGORY_RAIL_SMOOTH_WINDOW) -> list[float]:
    if not counts:
        return []
    smoothed: list[float] = []
    for index in range(len(counts)):
        window = counts[max(0, index - radius):min(len(counts), index + radius + 1)]
        smoothed.append(sum(window) / max(1, len(window)))
    return smoothed


def _group_shop_category_row_bands(
    counts: list[int],
    *,
    threshold_ratio: float = SHOP_CATEGORY_RAIL_THRESHOLD_RATIO,
    min_group_height: int = SHOP_CATEGORY_RAIL_MIN_GROUP_HEIGHT,
) -> list[tuple[int, int]]:
    if not counts:
        return []
    peak = max(counts)
    if peak <= 0:
        return []
    threshold = max(8, int(peak * threshold_ratio))
    smoothed_counts = _smooth_shop_category_row_counts(counts)
    groups: list[tuple[int, int]] = []
    start: int | None = None
    for y, count in enumerate(smoothed_counts):
        if count >= threshold:
            if start is None:
                start = y
        elif start is not None:
            if y - start >= min_group_height:
                groups.append((start, y - 1))
            start = None
    if start is not None and len(smoothed_counts) - start >= min_group_height:
        groups.append((start, len(smoothed_counts) - 1))
    return groups


def _shop_category_center_orange_score(image: "Image.Image", point: list[int], *, radius: int = 24) -> float:
    width, height = image.size
    center_x = int(point[0])
    center_y = int(point[1])
    left = max(0, center_x - radius)
    top = max(0, center_y - radius)
    right = min(width, center_x + radius + 1)
    bottom = min(height, center_y + radius + 1)
    if right <= left or bottom <= top:
        return 0.0
    patch = image.crop((left, top, right, bottom)).convert("RGB")
    orange_pixels = 0
    total_pixels = 0
    for red, green, blue in patch.getdata():
        total_pixels += 1
        if red >= 165 and 45 <= green <= 190 and blue <= 130 and red > green:
            orange_pixels += 1
    if total_pixels <= 0:
        return 0.0
    return orange_pixels / total_pixels


def selected_shop_category_from_image(image_path: str) -> dict[str, Any]:
    size = image_size(image_path)
    if not size:
        return {"ok": False, "reason": "image_size_unavailable"}
    if not looks_like_store_frame(image_path):
        return {"ok": False, "reason": "store_frame_not_visible"}
    rail_points = detect_shop_category_rail_points(image_path)
    visible_slots = VISIBLE_SHOP_CATEGORY_SLOTS_BY_COUNT.get(len(rail_points))
    if not rail_points or visible_slots is None or len(rail_points) != len(visible_slots):
        return {
            "ok": False,
            "reason": "dynamic_category_rail_unavailable",
            "detected_slots": len(rail_points),
        }
    try:
        from PIL import Image

        with Image.open(image_path) as image:
            scores = [_shop_category_center_orange_score(image, point) for point in rail_points]
    except Exception:
        return {"ok": False, "reason": "image_open_failed"}
    if not scores:
        return {"ok": False, "reason": "category_scores_unavailable"}
    best_index = max(range(len(scores)), key=scores.__getitem__)
    best_score = float(scores[best_index])
    other_scores = [float(score) for idx, score in enumerate(scores) if idx != best_index]
    second_score = max(other_scores) if other_scores else 0.0
    if best_score < 0.04 or best_score < second_score * 1.25:
        return {
            "ok": False,
            "reason": "dynamic_category_rail_unavailable",
            "best_score": round(best_score, 4),
            "second_score": round(second_score, 4),
            "detected_slots": len(rail_points),
        }
    category, label = visible_slots[best_index]
    return {
        "ok": True,
        "category": category,
        "label": label,
        "relative_point": rail_points[best_index],
        "detected_slots": len(rail_points),
        "confidence": round(min(0.93, 0.68 + best_score), 3),
        "reason": f"orange-selected dynamic category slot {best_index + 1}/{len(visible_slots)}: {label}",
        "orange_score": round(best_score, 4),
        "second_orange_score": round(second_score, 4),
    }


def selected_shop_category_from_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    image_path = str(metadata.get("image_path") or "")
    if not image_path:
        return {"ok": False, "reason": "image_path_unavailable"}
    observed = selected_shop_category_from_image(image_path)
    if observed.get("ok"):
        observed["page_type"] = _page_type_value(metadata, default="shop_page")
    return observed


def detect_shop_category_rail_points(image_path: str | None) -> list[list[int]]:
    if not image_path:
        return []
    try:
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
        width, height = image.size
        if width < 500 or height < 400:
            return []
        rail_left = 0
        rail_top = round(height * 0.12)
        rail_right = round(width * 0.12)
        rail_bottom = round(height * 0.96)
        rail = image.crop((rail_left, rail_top, rail_right, rail_bottom))
        if rail.width <= 0 or rail.height <= 0:
            return []
        bright_pixels: list[list[int]] = [[] for _ in range(rail.height)]
        for y in range(rail.height):
            row = bright_pixels[y]
            for x in range(rail.width):
                red, green, blue = rail.getpixel((x, y))
                is_neutral_bright = min(red, green, blue) >= 170 and (max(red, green, blue) - min(red, green, blue) <= 45)
                is_selected_orange = red >= 170 and 40 <= green <= 185 and blue <= 120
                if is_neutral_bright or is_selected_orange:
                    row.append(x)
        counts = [len(row) for row in bright_pixels]
        if not counts:
            return []
        groups = _group_shop_category_row_bands(counts)
        if len(groups) not in VISIBLE_SHOP_CATEGORY_SLOTS_BY_COUNT:
            return []
        points: list[list[int]] = []
        for start_y, end_y in groups:
            xs: list[int] = []
            ys: list[int] = []
            for y in range(start_y, end_y + 1):
                xs.extend(bright_pixels[y])
                ys.extend([y] * len(bright_pixels[y]))
            if not xs or not ys:
                return []
            center_x = rail_left + round(sum(xs) / len(xs))
            center_y = rail_top + round(sum(ys) / len(ys))
            points.append([center_x, center_y])
        points = consolidate_shop_category_rail_points(points)
        if len(points) not in VISIBLE_SHOP_CATEGORY_SLOTS_BY_COUNT:
            return []
        return points
    except Exception:
        return []


def category_point_from_metadata(
    metadata: dict[str, Any],
    category: object,
    *,
    allow_fallback: bool = True,
) -> dict[str, Any]:
    image_path = str(metadata.get("image_path") or "")
    size = image_size(image_path)
    if not size:
        return {"ok": False, "reason": "image_size_unavailable", "category": str(category or "")}
    if not looks_like_store_frame(image_path):
        return {"ok": False, "reason": "store_frame_not_visible", "category": str(category or "")}
    rail_points = detect_shop_category_rail_points(image_path)
    visible_slots = VISIBLE_SHOP_CATEGORY_SLOTS_BY_COUNT.get(len(rail_points))
    if visible_slots is not None:
        index = category_slot_index(category, visible_slots)
        if index is None:
            return {
                "ok": False,
                "reason": "category_not_visible_in_detected_rail",
                "category": normalize_shop_category(category),
                "detected_slots": len(rail_points),
            }
        key, label = visible_slots[index]
        point = rail_points[index]
        reason = f"dynamic visual category rail slot {index + 1}/{len(visible_slots)}: {label}"
        confidence = 0.76
    else:
        fallback_index = category_slot_index(category, SHOP_CATEGORY_SLOTS)
        if fallback_index is None:
            return {"ok": False, "reason": "unknown_category", "category": str(category or "")}
        key, label = SHOP_CATEGORY_SLOTS[fallback_index]
        if not allow_fallback:
            return {
                "ok": False,
                "reason": "dynamic_category_rail_unavailable",
                "category": key,
                "label": label,
                "detected_slots": len(rail_points),
            }
        width, height = size
        point = [round(width * SHOP_CATEGORY_X_FRACTION), round(height * SHOP_CATEGORY_Y_FRACTIONS[fallback_index])]
        reason = f"fallback visual category rail slot {fallback_index + 1}: {label}"
        confidence = 0.62
    return {
        "ok": True,
        "category": key,
        "label": label,
        "relative_point": point,
        "page_type": "shop_page",
        "reason": reason,
        "confidence": confidence,
    }


def default_store_scroll_decision(metadata: dict[str, Any], *, wheel_delta: int = -DEFAULT_SCROLL_WHEEL_DELTA) -> dict[str, Any]:
    size = image_size(str(metadata.get("image_path") or ""))
    if size:
        width, height = size
        point = [round(width * 0.56), round(height * 0.58)]
    else:
        point = [900, 700]
    return {
        "page_type": _page_type_value(metadata, default="shop_page"),
        "relative_point": point,
        "precise_scroll": True,
        "wheel_delta": int(wheel_delta),
        "reason": "autonomous weak-vision store scan: target not safely matched on current viewport, scroll product list",
    }


def default_payment_page_scroll_decision(
    metadata: dict[str, Any],
    *,
    wheel_delta: int = PAYMENT_AUTHORIZE_REVEAL_WHEEL_DELTA,
    precise_scroll: bool = True,
    reason: str = "",
) -> dict[str, Any]:
    decision = default_store_scroll_decision(metadata, wheel_delta=wheel_delta)
    decision["page_type"] = "payment_page"
    if precise_scroll:
        decision["precise_scroll"] = True
    decision["reason"] = (
        reason
        or "runner-owned first Steam reveal and QQMA payment-page follow-up scroll share the same bounded scroll contract"
    )
    return decision


def candidate_relative_point(candidate: dict[str, Any] | None) -> list[int] | None:
    if not isinstance(candidate, dict):
        return None
    for key in ("relative_center", "center", "click_point", "point"):
        value = candidate.get(key)
        if isinstance(value, list) and len(value) == 2:
            return [int(value[0]), int(value[1])]
    rect = candidate.get("rect") or candidate.get("bbox")
    if isinstance(rect, list) and len(rect) >= 4:
        return [round(int(rect[0]) + int(rect[2]) / 2), round(int(rect[1]) + int(rect[3]) / 2)]
    return None


def _dedupe_ocr_words(words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    deduped: list[dict[str, Any]] = []
    for word in words:
        text = _word_text(word)
        if not text:
            continue
        center_x, center_y = _word_center(word)
        replacement_index: int | None = None
        for index, existing in enumerate(deduped):
            if _word_text(existing) != text:
                continue
            existing_x, existing_y = _word_center(existing)
            if abs(existing_x - center_x) <= 8 and abs(existing_y - center_y) <= 8:
                replacement_index = index
                break
        if replacement_index is None:
            deduped.append(word)
            continue
        existing_confidence = float(deduped[replacement_index].get("confidence") or -1)
        confidence = float(word.get("confidence") or -1)
        if confidence > existing_confidence:
            deduped[replacement_index] = word
    return deduped


def _secondary_title_ocr_provider_name() -> str:
    return str(os.environ.get(SECONDARY_TITLE_OCR_PROVIDER_ENV) or "rapidocr").strip().lower()


def _record_rapidocr_failure(provider: str, stage: str, exc: Exception) -> None:
    _SECONDARY_TITLE_OCR_FAILURES[provider] = f"rapidocr {stage} failed: {type(exc).__name__}: {exc}"


def _rapidocr_failure(provider: str = "rapidocr") -> str | None:
    message = str(_SECONDARY_TITLE_OCR_FAILURES.get(provider) or "").strip()
    return message or None


def _append_blocker(metadata: dict[str, Any], blocker: str | None) -> None:
    text = str(blocker or "").strip()
    if not text:
        return
    blockers = metadata.setdefault("blockers", [])
    if not isinstance(blockers, list):
        blockers = metadata["blockers"] = [str(blockers)]
    if text not in blockers:
        blockers.append(text)


def _rapidocr_engine() -> Any | None:
    global _SECONDARY_TITLE_OCR_ENGINE
    provider = "rapidocr"
    if provider in _SECONDARY_TITLE_OCR_UNAVAILABLE:
        return None
    if _SECONDARY_TITLE_OCR_ENGINE is not None:
        return _SECONDARY_TITLE_OCR_ENGINE
    try:
        try:
            from rapidocr_onnxruntime import RapidOCR  # type: ignore
        except ModuleNotFoundError:
            from rapidocr import RapidOCR  # type: ignore

        _SECONDARY_TITLE_OCR_ENGINE = RapidOCR()
        _SECONDARY_TITLE_OCR_FAILURES.pop(provider, None)
    except Exception as exc:
        _record_rapidocr_failure(provider, "init", exc)
        _SECONDARY_TITLE_OCR_UNAVAILABLE.add(provider)
        return None
    return _SECONDARY_TITLE_OCR_ENGINE


def _rapidocr_rows(result: Any) -> list[Any]:
    if result is None:
        return []
    if hasattr(result, "boxes") and hasattr(result, "txts"):
        boxes = list(getattr(result, "boxes") or [])
        txts = list(getattr(result, "txts") or [])
        scores = list(getattr(result, "scores", []) or [])
        return [[box, txts[index], scores[index] if index < len(scores) else -1] for index, box in enumerate(boxes)]
    if isinstance(result, tuple) and result:
        return _rapidocr_rows(result[0])
    if isinstance(result, list):
        return result
    return []


def _rapidocr_words_from_image(image_path: str | None, *, source: str) -> list[dict[str, Any]]:
    if not image_path:
        return []
    engine = _rapidocr_engine()
    if engine is None:
        return []
    try:
        result = engine(str(image_path))
        _SECONDARY_TITLE_OCR_FAILURES.pop("rapidocr", None)
    except Exception as exc:
        _record_rapidocr_failure("rapidocr", "run", exc)
        return []
    words: list[dict[str, Any]] = []
    for row in _rapidocr_rows(result):
        try:
            box, text, score = row[0], str(row[1] or "").strip(), float(row[2] if len(row) > 2 else -1)
        except Exception:
            continue
        if not text:
            continue
        try:
            xs = [float(point[0]) for point in box]
            ys = [float(point[1]) for point in box]
        except Exception:
            continue
        left, top = min(xs), min(ys)
        right, bottom = max(xs), max(ys)
        words.append({
            "text": text,
            "left": round(left),
            "top": round(top),
            "width": max(1, round(right - left)),
            "height": max(1, round(bottom - top)),
            "confidence": score * 100 if 0 <= score <= 1 else score,
            "source": source,
        })
    return words


def _secondary_title_ocr_words_from_image(image_path: str | None) -> list[dict[str, Any]]:
    provider = _secondary_title_ocr_provider_name()
    if provider in {"", "0", "off", "none", "disabled"}:
        return []
    if provider not in {"auto", "rapidocr"}:
        return []
    return _rapidocr_words_from_image(image_path, source=f"secondary_title_ocr_{provider}")


def _store_title_roi_boxes(width: int, height: int) -> list[tuple[int, int, int, int]]:
    return [
        (round(width * 0.14), round(height * 0.62), round(width * 0.68), round(height * 0.90)),
        (round(width * 0.14), round(height * 0.42), round(width * 0.68), round(height * 0.68)),
        (round(width * 0.14), round(height * 0.20), round(width * 0.68), round(height * 0.46)),
        (round(width * 0.42), round(height * 0.20), round(width * 0.86), round(height * 0.46)),
    ]


def _focused_title_roi_boxes(
    width: int,
    height: int,
    focus_words: list[dict[str, Any]] | None,
) -> list[tuple[int, int, int, int]]:
    if not focus_words:
        return _store_title_roi_boxes(width, height)
    boxes: list[tuple[int, int, int, int]] = []
    for word in focus_words:
        center_x, center_y = _word_center(word)
        box_width = round(width * 0.54)
        box_height = round(height * 0.26)
        left = max(round(width * 0.14), round(center_x - box_width * 0.42))
        right = min(width, left + box_width)
        top = max(round(height * 0.18), round(center_y - box_height * 0.50))
        bottom = min(height, top + box_height)
        key = (round(left / 30), round(top / 30), round(right / 30), round(bottom / 30))
        if key not in {(round(item[0] / 30), round(item[1] / 30), round(item[2] / 30), round(item[3] / 30)) for item in boxes}:
            boxes.append((left, top, right, bottom))
    return boxes[:3]


def store_title_ocr_words_from_image(
    image_path: str | None,
    *,
    focus_words: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    if not image_path:
        return []
    try:
        from PIL import Image, ImageEnhance

        image = Image.open(image_path).convert("RGB")
    except Exception:
        return []
    words: list[dict[str, Any]] = []
    for left, top, right, bottom in _focused_title_roi_boxes(image.width, image.height, focus_words):
        scale = 3
        raw_crop = image.crop((left, top, right, bottom))
        enhanced_crop = ImageEnhance.Sharpness(ImageEnhance.Contrast(raw_crop).enhance(2.2)).enhance(1.8)
        secondary_crop = enhanced_crop.resize((raw_crop.width * scale, raw_crop.height * scale))
        with tempfile.NamedTemporaryFile(suffix=".png", delete=True) as temp_file:
            secondary_crop.save(temp_file.name)
            for word in _secondary_title_ocr_words_from_image(temp_file.name):
                try:
                    mapped = dict(word)
                    mapped["left"] = round(left + int(word["left"]) / scale)
                    mapped["top"] = round(top + int(word["top"]) / scale)
                    mapped["width"] = max(1, round(int(word["width"]) / scale))
                    mapped["height"] = max(1, round(int(word["height"]) / scale))
                    mapped["source"] = str(word.get("source") or "secondary_title_ocr")
                    words.append(mapped)
                except Exception:
                    continue
    return words


def ocr_words_from_image(image_path: str | None) -> list[dict[str, Any]]:
    if not image_path:
        return []
    words = _rapidocr_words_from_image(image_path, source="primary_ocr_rapidocr")
    return _dedupe_ocr_words(words)


def _word_center(word: dict[str, Any]) -> tuple[float, float]:
    return (
        float(word.get("left") or 0) + float(word.get("width") or 0) / 2,
        float(word.get("top") or 0) + float(word.get("height") or 0) / 2,
    )


def _gold_amount_from_word(
    word: dict[str, Any],
    *,
    image_size_value: tuple[int, int] | None,
    filter_store_resource_bar: bool = True,
) -> int | None:
    text = re.sub(r"(?<=\d)[,\s](?=\d)", "", str(word.get("text") or ""))
    match = GOLD_AMOUNT_TOKEN_RE.search(text)
    if not match:
        return None
    amount = int(match.group(1))
    if amount < 100 or amount > 100000:
        return None
    if image_size_value and filter_store_resource_bar:
        width, height = image_size_value
        center_x, center_y = _word_center(word)
        if center_x < width * 0.14 or center_y < height * 0.24:
            return None
    return amount


def _target_gold_amount(value: object) -> int | None:
    text = str(value or "")
    if "金" not in text:
        return None
    match = re.search(r"(\d[\d,\s]{1,8})\s*金", text)
    if not match:
        return None
    amount = int(re.sub(r"\D", "", match.group(1)) or "0")
    return amount if 100 <= amount <= 100000 else None


def _price_from_word(word: dict[str, Any]) -> str | None:
    text = str(word.get("text") or "").strip()
    match = STRICT_USD_PRICE_RE.search(text)
    if not match:
        return None
    return f"${match.group(1) or match.group(2)}"


def _looks_like_malformed_usd_price_word(word: dict[str, Any]) -> bool:
    text = str(word.get("text") or "").strip()
    if not text or _price_from_word(word):
        return False
    digits = re.sub(r"\D", "", text)
    if len(digits) < 3:
        return False
    return "$" in text or bool(re.search(r"[\.\',:;]", text))


def _price_value(value: object) -> float | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return float(text.replace("$", "").replace("USD", "").strip())
    except ValueError:
        match = PRICE_TOKEN_RE.search(text)
        return float(match.group(1) or match.group(2)) if match else None


def _prices_equal(left: object, right: object) -> bool:
    left_value = _price_value(left)
    right_value = _price_value(right)
    return left_value is not None and right_value is not None and abs(left_value - right_value) < 0.01


def _target_expected_price(dispatch: dict[str, Any]) -> float | None:
    return _price_value(dispatch.get("expected_usd_price") or dispatch.get("max_usd_price"))


def shop_product_title_rejection_reason(value: object) -> str | None:
    text = str(value or "").strip()
    lowered = text.lower()
    if any(term in lowered or term in text for term in SHOP_TITLE_FORBIDDEN_TERMS) or "://" in lowered or "/" in lowered:
        return "forbidden_title_term"
    normalized = re.sub(r"[\W_]+", "", text, flags=re.UNICODE)
    if len(normalized) < 4:
        return "title_too_short"
    symbol_count = sum(1 for char in text if not char.isalnum() and not "\u4e00" <= char <= "\u9fff" and not char.isspace())
    if symbol_count > max(3, len(text) * 0.22):
        return "symbol_noise"
    cjk_tokens = re.findall(r"[\u4e00-\u9fff]{2,}", text)
    latin_tokens = re.findall(r"[A-Za-z][A-Za-z0-9]{2,}", text)
    strong_cjk = [token for token in cjk_tokens if token not in SHOP_TITLE_NOISE_TERMS]
    strong_latin = [token for token in latin_tokens if len(token) >= 4 and token.lower() not in SHOP_TITLE_NOISE_TERMS]
    if not strong_cjk and not strong_latin:
        return "no_strong_title_token"
    if not strong_cjk:
        long_latin = [token for token in strong_latin if len(token) >= 5]
        latin_product_marker = re.search(r"\b(?:[IVX]{1,4}|mk|action|tank|pack|bundle|container|gold|premium)\b", lowered)
        if not long_latin:
            return "latin_title_too_short"
        if len(strong_latin) < 3 and not latin_product_marker:
            return "latin_title_missing_product_marker"
        if not latin_product_marker and not any(len(token) >= 7 for token in strong_latin):
            return "latin_title_weak"
    return None


def valid_shop_product_title_candidate(value: object) -> bool:
    return shop_product_title_rejection_reason(value) is None


def normalize_shop_product_title_ocr(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    # Tesseract often inserts one or two stray CJK glyphs inside compact WOTB
    # product terms. Normalize at the OCR-title owner so planner matching can
    # stay exact instead of growing fuzzy target fallbacks.
    text = re.sub(r"集[\u4e00-\u9fff]{0,2}装[\u4e00-\u9fff]{0,2}箱", "集装箱", text)
    return text


def _target_title_template_units(value: object) -> list[str]:
    text = _target_title_template_text(value)
    units: list[str] = []
    for token in re.findall(r"[A-Za-z0-9]+|[\u4e00-\u9fff]", text):
        if re.fullmatch(r"[A-Za-z0-9]+", token):
            units.append(token.lower())
        else:
            units.append(token)
    return units


def _target_title_template_text(value: object) -> str:
    text = str(value or "").strip()
    text = re.sub(r"(?:x|X|×|乘|[*])\s*\d{1,3}\b.*$", "", text).strip()
    text = re.sub(r"\$\s*\d+(?:\.\d{1,2})?", "", text)
    return normalize_shop_product_title_ocr(text.strip())


def _target_weak_evidence_words(
    words: list[dict[str, Any]],
    target_product_name: object,
    *,
    image_size_value: tuple[int, int] | None,
) -> list[dict[str, Any]]:
    target_units = _target_title_template_units(target_product_name)
    if not target_units:
        return []
    width = image_size_value[0] if image_size_value else 1200
    height = image_size_value[1] if image_size_value else 900
    min_shop_x = width * 0.14
    latin_targets = [unit for unit in target_units if re.fullmatch(r"[a-z0-9]+", unit)]
    cjk_targets = {unit for unit in target_units if re.fullmatch(r"[\u4e00-\u9fff]", unit)}
    evidence: list[dict[str, Any]] = []
    strong_latin_hits = 0
    cjk_hits: set[str] = set()
    for word in words:
        center_x, center_y = _word_center(word)
        if center_x < min_shop_x or center_y < height * 0.18:
            continue
        text = _word_text(word)
        if not text or PRICE_TOKEN_RE.search(text):
            continue
        word_units = _ocr_title_units_from_words([word])
        word_hit = False
        for unit in word_units:
            if unit in cjk_targets:
                cjk_hits.add(unit)
                word_hit = True
                continue
            if not re.fullmatch(r"[a-z0-9]+", unit):
                continue
            for target in latin_targets:
                if unit == target:
                    word_hit = True
                    if len(target) >= 3:
                        strong_latin_hits += 1
                    break
                if len(unit) >= 5 and len(target) >= 5 and difflib.SequenceMatcher(None, unit, target).ratio() >= 0.74:
                    word_hit = True
                    strong_latin_hits += 1
                    break
        if word_hit:
            evidence.append(word)
    if strong_latin_hits >= 1 or len(cjk_hits) >= 2:
        return evidence
    return []


def _ocr_title_units_from_words(words: list[dict[str, Any]]) -> list[str]:
    units: list[str] = []
    for word in words:
        for token in re.findall(r"[A-Za-z0-9]+|[\u4e00-\u9fff]", _word_text(word)):
            if re.fullmatch(r"[A-Za-z0-9]+", token):
                units.append(token.lower())
            else:
                units.append(token)
    return units


def _canonical_title_from_target_fill(words: list[dict[str, Any]], target_product_name: object) -> str | None:
    target_units = _target_title_template_units(target_product_name)
    if not target_units:
        return None
    line_text = "".join(_word_text(word) for word in words)
    if any(term in line_text for term in ("每个", "可能包含", "可能", "包含")):
        return None
    observed_units = _ocr_title_units_from_words(words)
    if not observed_units:
        return None
    index = 0
    matched: list[str] = []
    max_gap = 3
    gap = 0
    for unit in observed_units:
        if index >= len(target_units):
            break
        if unit == target_units[index]:
            matched.append(target_units[index])
            index += 1
            gap = 0
            continue
        if matched:
            gap += 1
            if gap > max_gap:
                return None
    if index != len(target_units):
        return None
    latin_target = [unit for unit in target_units if re.fullmatch(r"[a-z0-9]+", unit)]
    latin_observed = {unit for unit in observed_units if re.fullmatch(r"[a-z0-9]+", unit)}
    if latin_target and not all(unit in latin_observed for unit in latin_target):
        return None
    return _target_title_template_text(target_product_name)


def _join_shop_title_parts(parts: list[str]) -> str:
    output = ""
    previous_cjk = False
    for raw in parts:
        part = str(raw or "").strip()
        if not part:
            continue
        current_cjk = bool(re.fullmatch(r"[\u4e00-\u9fff]+", part))
        if not output:
            output = part
        elif current_cjk or previous_cjk:
            output += part
        else:
            output += f" {part}"
        previous_cjk = current_cjk
    return normalize_shop_product_title_ocr(output)


def _pick_target_matching_shop_title_part(parts: list[str], target_product_name: object) -> str | None:
    target = re.sub(r"[\W_]+", "", _target_title_template_text(target_product_name), flags=re.UNICODE).lower()
    if len(target) < 4:
        return None
    best: tuple[int, str] | None = None
    for part in parts:
        normalized = re.sub(r"[\W_]+", "", normalize_shop_product_title_ocr(part), flags=re.UNICODE).lower()
        if len(normalized) < 4:
            continue
        if normalized in target or target in normalized:
            score = len(normalized)
            if best is None or score > best[0]:
                best = (score, normalize_shop_product_title_ocr(part))
    return best[1] if best else None


def _split_shop_title_clusters(words: list[dict[str, Any]], *, max_gap_px: float) -> list[list[dict[str, Any]]]:
    clusters: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    previous_right: int | None = None
    for word in sorted(words, key=lambda item: int(item.get("left") or 0)):
        left = int(word.get("left") or 0)
        right = left + int(word.get("width") or 0)
        if current and previous_right is not None and left - previous_right > max_gap_px:
            clusters.append(current)
            current = []
        current.append(word)
        previous_right = right
    if current:
        clusters.append(current)
    return clusters


def visual_shop_product_candidate_rejections_from_ocr_words(
    words: list[dict[str, Any]],
    *,
    image_size_value: tuple[int, int] | None,
) -> list[dict[str, Any]]:
    """Audit rejected observed title+USD pairings without changing live candidates."""
    if not words:
        return []
    width = image_size_value[0] if image_size_value else 1200
    height = image_size_value[1] if image_size_value else 900
    min_shop_x = width * 0.14
    price_words: list[tuple[dict[str, Any], str]] = []
    title_words: list[dict[str, Any]] = []
    rejections: list[dict[str, Any]] = []
    for word in words:
        if str(word.get("source") or "").endswith("_ocr_text"):
            continue
        text = _word_text(word)
        if not text:
            continue
        if "\t" in text or text.count("\n") > 1:
            rejections.append({"reason": "multiline_or_tsv_word", "text": text})
            continue
        if sum(1 for char in text if char.isdigit()) > max(8, len(text) * 0.35):
            rejections.append({"reason": "digit_heavy_word", "text": text})
            continue
        if float(word.get("confidence") or 0) < 0:
            rejections.append({"reason": "negative_ocr_confidence", "text": text})
            continue
        center_x, center_y = _word_center(word)
        if center_x < min_shop_x or center_y < height * 0.18:
            continue
        price = _price_from_word(word)
        if price:
            price_words.append((word, price))
        elif re.search(r"[\w\u4e00-\u9fff]", text, re.UNICODE):
            normalized_word = re.sub(r"[\W_]+", "", text, flags=re.UNICODE)
            if normalized_word.isdigit():
                rejections.append({"reason": "numeric_title_word", "text": text})
                continue
            if len(normalized_word) < 2 and not re.search(r"[\u4e00-\u9fff]", normalized_word):
                rejections.append({"reason": "short_title_word", "text": text})
                continue
            title_words.append(word)

    seen: set[tuple[str, str, str]] = set()
    for price_word, price_text in price_words:
        price_x, price_y = _word_center(price_word)
        nearby: list[dict[str, Any]] = []
        for word in title_words:
            word_x, word_y = _word_center(word)
            if abs(price_y - word_y) > max(430.0, height * 0.50):
                continue
            if abs(word_x - price_x) > max(260.0, width * 0.30):
                continue
            nearby.append(word)
        if not nearby:
            rejections.append({"reason": "price_without_nearby_title", "price_text": price_text})
            continue
        nearby = sorted(nearby, key=lambda item: (int(item.get("top") or 0), int(item.get("left") or 0)))
        product_name = " ".join(dict.fromkeys(_word_text(word) for word in nearby if _word_text(word) and not PRICE_TOKEN_RE.search(_word_text(word)))).strip()
        reason = shop_product_title_rejection_reason(product_name)
        if not reason:
            continue
        key = (reason, product_name, price_text)
        if key in seen:
            continue
        seen.add(key)
        left = min([int(word.get("left") or 0) for word in nearby] + [int(price_word.get("left") or 0)])
        top = min([int(word.get("top") or 0) for word in nearby] + [int(price_word.get("top") or 0)])
        right = max(
            [int(word.get("left") or 0) + int(word.get("width") or 0) for word in nearby]
            + [int(price_word.get("left") or 0) + int(price_word.get("width") or 0)]
        )
        bottom = max(
            [int(word.get("top") or 0) + int(word.get("height") or 0) for word in nearby]
            + [int(price_word.get("top") or 0) + int(price_word.get("height") or 0)]
        )
        rejections.append({
            "reason": reason,
            "product_name": product_name,
            "price_text": price_text,
            "bbox": [left, top, right - left, bottom - top],
            "source": "visual_ocr_shop_title_usd_card_rejected",
        })
    return rejections


def _variant_quantity_from_text(value: object) -> int | None:
    text = str(value or "").strip().replace(" ", "")
    match = VARIANT_QUANTITY_TOKEN_RE.search(text)
    if not match:
        return None
    quantity = int(match.group(1))
    return quantity if quantity > 0 else None


def target_variant_quantity(value: object) -> int | None:
    text = str(value or "").strip()
    match = re.search(r"(?:x|X|×|乘|[*])\s*(\d{1,3})(?!\d)", text)
    if not match:
        return None
    quantity = int(match.group(1))
    return quantity if quantity > 0 else None


def visual_detail_variant_candidates_from_ocr_words(
    words: list[dict[str, Any]],
    *,
    image_size_value: tuple[int, int] | None,
) -> list[dict[str, Any]]:
    if not words:
        return []
    width = image_size_value[0] if image_size_value else 1200
    height = image_size_value[1] if image_size_value else 900
    quantity_words: list[tuple[dict[str, Any], int]] = []
    price_words: list[tuple[dict[str, Any], str]] = []
    for word in words:
        if float(word.get("confidence") or -1) < 10:
            continue
        center_x, center_y = _word_center(word)
        if center_y < height * 0.45:
            continue
        quantity = _variant_quantity_from_text(word.get("text"))
        price = _price_from_word(word)
        if quantity is not None:
            quantity_words.append((word, quantity))
        if price:
            price_words.append((word, price))

    candidates: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()
    for quantity_word, quantity in quantity_words:
        quantity_x, quantity_y = _word_center(quantity_word)
        best: tuple[float, dict[str, Any], str] | None = None
        for price_word, price_text in price_words:
            price_x, price_y = _word_center(price_word)
            dy = abs(price_y - quantity_y)
            dx = abs(price_x - quantity_x)
            same_row = dy <= max(38.0, height * 0.055) and dx <= max(260.0, width * 0.24)
            stacked_column = (
                price_y < quantity_y
                and (quantity_y - price_y) <= max(170.0, height * 0.11)
                and dx <= max(75.0, width * 0.055)
            )
            if not same_row and not stacked_column:
                continue
            if same_row:
                score = dy * 2.0 + dx * 0.25
            else:
                score = dx * 2.0 + abs((quantity_y - price_y) - height * 0.07) * 0.2
            if best is None or score < best[0]:
                best = (score, price_word, price_text)
        if best is None:
            continue
        _score, price_word, price_text = best
        key = (quantity, price_text)
        if key in seen:
            continue
        seen.add(key)
        left = min(int(quantity_word["left"]), int(price_word["left"]))
        top = min(int(quantity_word["top"]), int(price_word["top"]))
        right = max(int(quantity_word["left"]) + int(quantity_word["width"]), int(price_word["left"]) + int(price_word["width"]))
        bottom = max(int(quantity_word["top"]) + int(quantity_word["height"]), int(price_word["top"]) + int(price_word["height"]))
        candidates.append({
            "variant_label": f"x{quantity}",
            "quantity": quantity,
            "price_text": price_text,
            "relative_center": [round(quantity_x), round(quantity_y)],
            "bbox": [left, top, right - left, bottom - top],
            "source": "visual_ocr_detail_variant_quantity_usd",
        })
    return candidates


def _ocr_words_from_metadata(metadata: dict[str, Any]) -> list[dict[str, Any]]:
    words = metadata.get("ocr_words")
    if isinstance(words, list):
        return [word for word in words if isinstance(word, dict)]
    return ocr_words_from_image(str(metadata.get("image_path") or ""))


def visual_target_detail_variant_candidate(dispatch: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any] | None:
    target_quantity = target_variant_quantity(dispatch.get("target_product_name"))
    expected_price = _target_expected_price(dispatch)
    if target_quantity is None or expected_price is None:
        return None
    words = _ocr_words_from_metadata(metadata)
    size = image_size(str(metadata.get("image_path") or ""))
    candidates = visual_detail_variant_candidates_from_ocr_words(words, image_size_value=size)
    for candidate in candidates:
        if int(candidate.get("quantity") or 0) != target_quantity:
            continue
        if not _prices_equal(candidate.get("price_text"), expected_price):
            continue
        enriched = dict(candidate)
        enriched["product_name"] = str(dispatch.get("target_product_name") or "")
        return enriched
    target_quantity_words = [
        word
        for word in words
        if float(word.get("confidence") or -1) >= 10
        and _variant_quantity_from_text(word.get("text")) == target_quantity
    ]
    if target_quantity_words:
        width = size[0] if size else 1200
        height = size[1] if size else 900
        for quantity_word in sorted(target_quantity_words, key=lambda item: _word_center(item)[1], reverse=True):
            quantity_x, quantity_y = _word_center(quantity_word)
            for word in words:
                if float(word.get("confidence") or -1) < 10:
                    continue
                if not _looks_like_malformed_usd_price_word(word):
                    continue
                price_x, price_y = _word_center(word)
                if price_y >= quantity_y:
                    continue
                if (quantity_y - price_y) > max(170.0, height * 0.11):
                    continue
                if abs(price_x - quantity_x) > max(75.0, width * 0.055):
                    continue
                return {
                    "variant_label": f"x{target_quantity}",
                    "quantity": target_quantity,
                    "price_text": f"${expected_price:.2f}",
                    "relative_center": [round(quantity_x), round(quantity_y)],
                    "bbox": [
                        int(quantity_word.get("left") or 0),
                        int(word.get("top") or 0),
                        max(
                            int(quantity_word.get("left") or 0) + int(quantity_word.get("width") or 0),
                            int(word.get("left") or 0) + int(word.get("width") or 0),
                        ) - min(int(quantity_word.get("left") or 0), int(word.get("left") or 0)),
                        max(
                            int(quantity_word.get("top") or 0) + int(quantity_word.get("height") or 0),
                            int(word.get("top") or 0) + int(word.get("height") or 0),
                        ) - int(word.get("top") or 0),
                    ],
                    "source": "visual_ocr_detail_variant_quantity_price_fallback",
                    "product_name": str(dispatch.get("target_product_name") or ""),
                    "price_evidence_text": str(word.get("text") or ""),
                }
    if size:
        width, height = size
        for word in words:
            if float(word.get("confidence") or -1) < 10:
                continue
            price = _price_from_word(word)
            if not price or not _prices_equal(price, expected_price):
                continue
            price_x, price_y = _word_center(word)
            if price_x < width * 0.45 or price_y < height * 0.70:
                continue
            return {
                "variant_label": f"x{target_quantity}",
                "quantity": target_quantity,
                "price_text": price,
                "relative_center": [round(price_x), round(height * 0.847)],
                "bbox": [
                    int(word.get("left") or 0),
                    int(word.get("top") or 0),
                    int(word.get("width") or 0),
                    int(word.get("height") or 0),
                ],
                "source": "visual_ocr_detail_variant_price_column",
                "product_name": str(dispatch.get("target_product_name") or ""),
            }
    return None


def visual_target_detail_buy_candidate(dispatch: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any] | None:
    image_path = str(metadata.get("image_path") or "")
    buy_point = green_product_buy_button_point(image_path)
    if not buy_point:
        return None
    expected_price = _target_expected_price(dispatch)
    if expected_price is None:
        return None
    size = image_size(image_path)
    width = size[0] if size else 1200
    height = size[1] if size else 900
    words = _ocr_words_from_metadata(metadata)
    price_words = [
        (word, price)
        for word in words
        for price in [_price_from_word(word)]
        if price
        and _word_center(word)[0] > width * 0.55
        and height * 0.55 < _word_center(word)[1] < min(height * 0.96, buy_point[1] + height * 0.08)
    ]
    if not any(_prices_equal(price, expected_price) for _word, price in price_words):
        return None
    observed_title = visible_detail_product_title_evidence(
        dispatch.get("target_product_name"),
        words,
        image_size_value=size,
        buy_point=buy_point,
    )
    if not observed_title:
        return None
    target_quantity = target_variant_quantity(dispatch.get("target_product_name"))
    if target_quantity is not None:
        variant = visual_target_detail_variant_candidate(dispatch, metadata)
        if not variant:
            return None
    return {
        "product_name": observed_title,
        "variant_label": observed_title,
        "price_text": f"${expected_price:.2f}",
        "title_evidence_text": observed_title,
        "relative_center": buy_point,
        "source": "visual_ocr_detail_buy_title_price_green_button",
    }


def visible_detail_product_title_evidence(
    target_product_name: object,
    words: list[dict[str, Any]],
    *,
    image_size_value: tuple[int, int] | None,
    buy_point: list[int] | None = None,
) -> str | None:
    if not words:
        return None
    target_label = normalize_label(target_product_name)
    if not target_label:
        return None
    width = image_size_value[0] if image_size_value else 1200
    height = image_size_value[1] if image_size_value else 900
    title_bottom_limit = min(
        height * 0.76,
        (buy_point[1] - height * 0.06) if isinstance(buy_point, list) and len(buy_point) == 2 else height * 0.76,
    )
    title_words: list[dict[str, Any]] = []
    for word in words:
        text = _word_text(word)
        if not text or PRICE_TOKEN_RE.search(text):
            continue
        if str(word.get("source") or "").endswith("_ocr_text"):
            continue
        if float(word.get("confidence") or 0) < 5:
            continue
        center_x, center_y = _word_center(word)
        if center_x < width * 0.08 or center_x > width * 0.84:
            continue
        if center_y < height * 0.16 or center_y > title_bottom_limit:
            continue
        if shop_product_title_rejection_reason(text):
            continue
        title_words.append(word)
    if not title_words:
        return None

    lines: list[list[dict[str, Any]]] = []
    for word in sorted(title_words, key=lambda item: (int(item.get("top") or 0), int(item.get("left") or 0))):
        word_y = _word_center(word)[1]
        for line in lines:
            line_y = sum(_word_center(item)[1] for item in line) / len(line)
            if abs(word_y - line_y) <= max(28.0, height * 0.03):
                line.append(word)
                break
        else:
            lines.append([word])

    for line in lines:
        line = sorted(line, key=lambda item: int(item.get("left") or 0))
        clusters = _split_shop_title_clusters(line, max_gap_px=max(140.0, width * 0.10))
        for cluster in clusters:
            title_parts: list[str] = []
            for word in cluster:
                text = _word_text(word)
                if text and text not in title_parts:
                    title_parts.append(text)
            if not title_parts:
                continue
            observed_title = (
                _canonical_title_from_target_fill(cluster, target_product_name)
                or _pick_target_matching_shop_title_part(title_parts, target_product_name)
                or _join_shop_title_parts(title_parts)
            )
            if not observed_title or shop_product_title_rejection_reason(observed_title):
                continue
            if labels_match(target_label, normalize_label(observed_title)):
                return observed_title
    return None


def _word_text(value: dict[str, Any]) -> str:
    return str(value.get("text") or "").strip()


def _word_text_has_zero(value: dict[str, Any]) -> bool:
    text = _word_text(value)
    if not text:
        return False
    normalized = text.replace("O", "0").replace("o", "0")
    return bool(re.search(r"(?<!\d)0(?!\d)", normalized))


def visual_detail_out_of_stock_marker(dispatch: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any] | None:
    """Return a terminal marker when the current target detail page says remaining 0."""
    image_path = str(metadata.get("image_path") or "")
    expected_price = _target_expected_price(dispatch)
    if expected_price is None:
        return None
    if not looks_like_product_detail_frame(image_path):
        return None
    words = _ocr_words_from_metadata(metadata)
    if not words:
        return None
    size = image_size(image_path)
    width = size[0] if size else 1200
    height = size[1] if size else 900
    price_seen = False
    remaining_words: list[dict[str, Any]] = []
    zero_words: list[dict[str, Any]] = []
    combined_text = " ".join(_word_text(word) for word in words)
    for word in words:
        if float(word.get("confidence") or -1) < 5:
            continue
        center_x, center_y = _word_center(word)
        price = _price_from_word(word)
        if price and _prices_equal(price, expected_price):
            price_seen = True
        text = _word_text(word)
        if "剩余" in text or "剩" in text:
            remaining_words.append(word)
        if _word_text_has_zero(word) and center_y > height * 0.35:
            zero_words.append(word)
    if not price_seen:
        return None
    remaining_zero = bool(re.search(r"剩\s*余\s*[:：]?\s*0(?!\d)|剩余0(?!\d)", combined_text.replace(" ", "")))
    if not remaining_zero:
        for remaining_word in remaining_words:
            rx, ry = _word_center(remaining_word)
            for zero_word in zero_words:
                zx, zy = _word_center(zero_word)
                if abs(zy - ry) <= max(36.0, height * 0.045) and abs(zx - rx) <= max(210.0, width * 0.18):
                    remaining_zero = True
                    break
            if remaining_zero:
                break
    if not remaining_zero:
        return None
    evidence_words = []
    for word in remaining_words + zero_words:
        text = _word_text(word)
        if text and text not in evidence_words:
            evidence_words.append(text)
    return {
        "marker": "out_of_stock_remaining_zero",
        "target_product_name": str(dispatch.get("target_product_name") or ""),
        "expected_usd_price": f"${expected_price:.2f}",
        "page_type": _page_type_value(metadata, default="product_detail_page"),
        "screenshot_path": image_path,
        "metadata_path": str(metadata.get("metadata_path") or ""),
        "evidence_text": " ".join(evidence_words[:8]) or "剩余0",
        "source": "visual_ocr_detail_remaining_zero",
    }


def visual_gold_product_candidates_from_ocr_words(
    words: list[dict[str, Any]],
    *,
    image_size_value: tuple[int, int] | None,
    image_path: str | None = None,
    target_product_name: object = "",
) -> list[dict[str, Any]]:
    if not words:
        return []
    width = image_size_value[0] if image_size_value else 1200
    height = image_size_value[1] if image_size_value else 900
    max_dx = max(85.0, width * 0.075)
    max_dy = max(75.0, height * 0.12)
    amount_words: list[tuple[dict[str, Any], int]] = []
    price_words: list[tuple[dict[str, Any], str]] = []
    for word in words:
        if float(word.get("confidence") or -1) < 15:
            continue
        amount = _gold_amount_from_word(word, image_size_value=image_size_value)
        price = _price_from_word(word)
        if amount is not None:
            amount_words.append((word, amount))
        if price:
            price_words.append((word, price))

    candidates: list[dict[str, Any]] = []
    seen: set[tuple[int, str, int]] = set()
    for price_word, price_text in price_words:
        price_x, price_y = _word_center(price_word)
        best: tuple[float, dict[str, Any], int] | None = None
        for amount_word, amount in amount_words:
            amount_x, amount_y = _word_center(amount_word)
            dx = abs(amount_x - price_x)
            dy = abs(amount_y - price_y)
            if dx > max_dx or dy > max_dy or dy < 18:
                continue
            score = dx + dy * 0.35
            if best is None or score < best[0]:
                best = (score, amount_word, amount)
        if best is None:
            continue
        _score, amount_word, amount = best
        amount_x, amount_y = _word_center(amount_word)
        key = (amount, price_text, round(amount_x / 20))
        if key in seen:
            continue
        seen.add(key)
        left = min(int(amount_word["left"]), int(price_word["left"]))
        top = min(int(amount_word["top"]), int(price_word["top"]))
        right = max(int(amount_word["left"]) + int(amount_word["width"]), int(price_word["left"]) + int(price_word["width"]))
        bottom = max(int(amount_word["top"]) + int(amount_word["height"]), int(price_word["top"]) + int(price_word["height"]))
        candidates.append({
            "product_name": f"{amount}金币",
            "price_text": price_text,
            "relative_center": [round(amount_x), round(amount_y)],
            "bbox": [left, top, right - left, bottom - top],
            "source": "visual_ocr_gold_price_column",
        })
    target_amount = _target_gold_amount(target_product_name)
    if target_amount and not any(candidate.get("product_name") == f"{target_amount}金币" for candidate in candidates):
        digit_words = [
            word for word in words
            if float(word.get("confidence") or -1) >= 15
            and re.fullmatch(r"\d[\d\s,:：]{2,8}", _word_text(word))
        ]
        for price_word, price_text in price_words:
            price_x, price_y = _word_center(price_word)
            best: tuple[float, dict[str, Any]] | None = None
            for digit_word in digit_words:
                digit_x, digit_y = _word_center(digit_word)
                dx = abs(digit_x - price_x)
                dy = abs(digit_y - price_y)
                if dx > max_dx or dy > max_dy or dy < 18:
                    continue
                score = dx + dy * 0.35
                if best is None or score < best[0]:
                    best = (score, digit_word)
            if best is None:
                continue
            _score, amount_word = best
            amount_x, amount_y = _word_center(amount_word)
            key = (target_amount, price_text, round(amount_x / 20))
            if key in seen:
                continue
            seen.add(key)
            left = min(int(amount_word["left"]), int(price_word["left"]))
            top = min(int(amount_word["top"]), int(price_word["top"]))
            right = max(int(amount_word["left"]) + int(amount_word["width"]), int(price_word["left"]) + int(price_word["width"]))
            bottom = max(int(amount_word["top"]) + int(amount_word["height"]), int(price_word["top"]) + int(price_word["height"]))
            candidates.append({
                "product_name": f"{target_amount}金币",
                "price_text": price_text,
                "relative_center": [round(amount_x), round(amount_y)],
                "bbox": [left, top, right - left, bottom - top],
                "source": "visual_ocr_target_gold_price_column",
            })
    if image_path and looks_like_product_detail_frame(image_path):
        buy_point = green_product_buy_button_point(image_path)
        if buy_point:
            detail_amount_words = [
                (word, amount)
                for word in words
                if float(word.get("confidence") or -1) >= 15
                for amount in [_gold_amount_from_word(word, image_size_value=image_size_value, filter_store_resource_bar=False)]
                if amount is not None
            ]
            title_amounts = [
                (word, amount)
                for word, amount in detail_amount_words
                if _word_center(word)[1] < height * 0.28 and width * 0.25 < _word_center(word)[0] < width * 0.72
            ]
            detail_prices = [
                (word, price)
                for word, price in price_words
                if _word_center(word)[0] > width * 0.58 and _word_center(word)[1] > height * 0.65
            ]
            if title_amounts and detail_prices:
                amount_word, amount = sorted(title_amounts, key=lambda item: _word_center(item[0])[1])[0]
                price_word, price_text = sorted(detail_prices, key=lambda item: _word_center(item[0])[1], reverse=True)[0]
                left = min(int(amount_word["left"]), int(price_word["left"]), buy_point[0])
                top = min(int(amount_word["top"]), int(price_word["top"]), buy_point[1])
                right = max(int(amount_word["left"]) + int(amount_word["width"]), int(price_word["left"]) + int(price_word["width"]), buy_point[0])
                bottom = max(int(amount_word["top"]) + int(amount_word["height"]), int(price_word["top"]) + int(price_word["height"]), buy_point[1])
                candidates.append({
                    "product_name": f"{amount}金币",
                    "price_text": price_text,
                    "relative_center": buy_point,
                    "bbox": [left, top, right - left, bottom - top],
                    "source": "visual_ocr_gold_detail_buy_button",
                })
    return candidates


def visual_shop_product_candidates_from_ocr_words(
    words: list[dict[str, Any]],
    *,
    image_size_value: tuple[int, int] | None,
    target_product_name: object = "",
) -> list[dict[str, Any]]:
    """Build observed shop USD-card candidates from OCR words.

    This intentionally emits observed title+price cards only. It does not infer
    the target product from keywords; the purchase planner owns target matching.
    """
    if not words:
        return []
    width = image_size_value[0] if image_size_value else 1200
    height = image_size_value[1] if image_size_value else 900
    min_shop_x = width * 0.14
    price_words: list[tuple[dict[str, Any], str]] = []
    title_words: list[dict[str, Any]] = []
    for word in words:
        if str(word.get("source") or "").endswith("_ocr_text"):
            continue
        text = _word_text(word)
        if not text:
            continue
        if "\t" in text or text.count("\n") > 1:
            continue
        if sum(1 for char in text if char.isdigit()) > max(8, len(text) * 0.35):
            continue
        if float(word.get("confidence") or 0) < 0:
            continue
        center_x, center_y = _word_center(word)
        if center_x < min_shop_x or center_y < height * 0.18:
            continue
        price = _price_from_word(word)
        if price:
            price_words.append((word, price))
        elif re.search(r"[\w\u4e00-\u9fff]", text, re.UNICODE):
            normalized_word = re.sub(r"[\W_]+", "", text, flags=re.UNICODE)
            if normalized_word.isdigit() or (len(normalized_word) < 2 and not re.search(r"[\u4e00-\u9fff]", normalized_word)):
                continue
            title_words.append(word)

    candidates: list[dict[str, Any]] = []
    seen: set[tuple[str, str, int, int]] = set()
    for price_word, price_text in price_words:
        price_x, price_y = _word_center(price_word)
        nearby: list[dict[str, Any]] = []
        for word in title_words:
            word_x, word_y = _word_center(word)
            if abs(price_y - word_y) > max(430.0, height * 0.50):
                continue
            if abs(word_x - price_x) > max(260.0, width * 0.30):
                continue
            nearby.append(word)
        if not nearby:
            continue
        nearby = sorted(nearby, key=lambda item: (int(item.get("top") or 0), int(item.get("left") or 0)))
        lines: list[list[dict[str, Any]]] = []
        for word in nearby:
            word_y = _word_center(word)[1]
            for line in lines:
                line_y = sum(_word_center(item)[1] for item in line) / len(line)
                if abs(word_y - line_y) <= max(34.0, height * 0.04):
                    line.append(word)
                    break
            else:
                lines.append([word])
        if not lines:
            continue
        def line_score(line: list[dict[str, Any]]) -> float:
            line_text = "".join(_word_text(item) for item in line)
            normalized = re.sub(r"[\W_]+", "", line_text, flags=re.UNICODE)
            if len(normalized) < 4:
                return -1.0
            line_parts: list[str] = []
            for item in line:
                text = _word_text(item)
                if text and not PRICE_TOKEN_RE.search(text) and text not in line_parts:
                    line_parts.append(text)
            if not valid_shop_product_title_candidate(_join_shop_title_parts(line_parts)):
                return -1.0
            avg_y = sum(_word_center(item)[1] for item in line) / len(line)
            confidence = sum(float(item.get("confidence") or 0) for item in line)
            return confidence + len(normalized) * 8.0 - abs(avg_y - price_y) * 0.04

        best_line = sorted(max(lines, key=line_score), key=lambda item: int(item.get("left") or 0))
        if line_score(best_line) < 0:
            continue
        title_clusters = _split_shop_title_clusters(best_line, max_gap_px=max(120.0, width * 0.09))
        for cluster in title_clusters:
            cluster_left = min(int(word.get("left") or 0) for word in cluster)
            cluster_right = max(int(word.get("left") or 0) + int(word.get("width") or 0) for word in cluster)
            cluster_center_x = (cluster_left + cluster_right) / 2
            if abs(cluster_center_x - price_x) > max(220.0, width * 0.15):
                continue
            title_parts: list[str] = []
            for word in cluster:
                text = _word_text(word)
                if not text or PRICE_TOKEN_RE.search(text):
                    continue
                if text not in title_parts:
                    title_parts.append(text)
            product_name = _pick_target_matching_shop_title_part(title_parts, target_product_name) or _join_shop_title_parts(title_parts)
            normalized_title = re.sub(r"[\W_]+", "", product_name, flags=re.UNICODE)
            if len(normalized_title) < 4:
                continue
            if not valid_shop_product_title_candidate(product_name):
                continue
            left = min([int(word.get("left") or 0) for word in cluster] + [int(price_word.get("left") or 0)])
            top = min([int(word.get("top") or 0) for word in cluster] + [int(price_word.get("top") or 0)])
            right = max(
                [int(word.get("left") or 0) + int(word.get("width") or 0) for word in cluster]
                + [int(price_word.get("left") or 0) + int(price_word.get("width") or 0)]
            )
            bottom = max(
                [int(word.get("top") or 0) + int(word.get("height") or 0) for word in cluster]
                + [int(price_word.get("top") or 0) + int(price_word.get("height") or 0)]
            )
            key = (normalized_title.lower(), price_text, round(left / 25), round(top / 25))
            if key in seen:
                continue
            seen.add(key)
            candidates.append({
                "product_name": product_name,
                "price_text": price_text,
                "relative_center": [round((left + right) / 2), round((top + bottom) / 2)],
                "bbox": [left, top, right - left, bottom - top],
                "source": "visual_ocr_shop_title_usd_card",
            })
    return candidates


def visual_shop_product_title_anchor_candidates_from_ocr_words(
    words: list[dict[str, Any]],
    *,
    image_size_value: tuple[int, int] | None,
    target_product_name: object = "",
) -> list[dict[str, Any]]:
    """Build observed shop title anchors when the card price is not readable.

    These anchors are intentionally weaker than USD-card candidates. They let
    the runner open an exact visible title and rely on the detail-page USD
    post-check, but they must not be treated as price-verified products.
    """
    if not words:
        return []
    width = image_size_value[0] if image_size_value else 1200
    height = image_size_value[1] if image_size_value else 900
    min_shop_x = width * 0.14
    target_units = set(_target_title_template_units(target_product_name))
    title_words: list[dict[str, Any]] = []
    for word in words:
        if str(word.get("source") or "").endswith("_ocr_text"):
            continue
        text = _word_text(word)
        if not text or PRICE_TOKEN_RE.search(text):
            continue
        if "\t" in text or text.count("\n") > 1:
            continue
        if sum(1 for char in text if char.isdigit()) > max(8, len(text) * 0.35):
            continue
        if float(word.get("confidence") or 0) < 0:
            continue
        center_x, center_y = _word_center(word)
        if center_x < min_shop_x or center_y < height * 0.18:
            continue
        normalized_word = re.sub(r"[\W_]+", "", text, flags=re.UNICODE)
        if normalized_word.isdigit() or (
            len(normalized_word) < 2
            and not re.search(r"[\u4e00-\u9fff]", normalized_word)
            and normalized_word.lower() not in target_units
        ):
            continue
        title_words.append(word)

    lines: list[list[dict[str, Any]]] = []
    for word in sorted(title_words, key=lambda item: (int(item.get("top") or 0), int(item.get("left") or 0))):
        word_y = _word_center(word)[1]
        for line in lines:
            line_y = sum(_word_center(item)[1] for item in line) / len(line)
            if abs(word_y - line_y) <= max(28.0, height * 0.028):
                line.append(word)
                break
        else:
            lines.append([word])

    candidates: list[dict[str, Any]] = []
    seen: set[tuple[str, int, int]] = set()
    for line in lines:
        line = sorted(line, key=lambda item: int(item.get("left") or 0))
        deduped: list[dict[str, Any]] = []
        for word in line:
            text = _word_text(word)
            word_x, word_y = _word_center(word)
            if any(
                _word_text(existing) == text
                and abs(_word_center(existing)[0] - word_x) <= 18
                and abs(_word_center(existing)[1] - word_y) <= 18
                for existing in deduped
            ):
                continue
            deduped.append(word)
        title_clusters = _split_shop_title_clusters(deduped, max_gap_px=max(120.0, width * 0.09))
        for cluster in title_clusters:
            title_parts = []
            for word in cluster:
                text = _word_text(word)
                if text and text not in title_parts:
                    title_parts.append(text)
            line_text = "".join(title_parts)
            if any(term in line_text for term in ("每个", "可能包含", "可能", "包含")):
                continue
            product_name = (
                _canonical_title_from_target_fill(cluster, target_product_name)
                or _pick_target_matching_shop_title_part(title_parts, target_product_name)
                or _join_shop_title_parts(title_parts)
            )
            normalized_title = re.sub(r"[\W_]+", "", product_name, flags=re.UNICODE)
            if len(normalized_title) < 4:
                continue
            if not valid_shop_product_title_candidate(product_name):
                continue
            left = min(int(word.get("left") or 0) for word in cluster)
            top = min(int(word.get("top") or 0) for word in cluster)
            right = max(int(word.get("left") or 0) + int(word.get("width") or 0) for word in cluster)
            bottom = max(int(word.get("top") or 0) + int(word.get("height") or 0) for word in cluster)
            key = (normalized_title.lower(), round(left / 25), round(top / 25))
            if key in seen:
                continue
            seen.add(key)
            click_x = round((left + right) / 2)
            is_pass_family_title = any(term in product_name for term in ("战令", "通行证"))
            if is_pass_family_title:
                title_height = max(1, bottom - top)
                title_body_offset = min(height * 0.18, max(64.0, title_height * 3.0))
                click_y = round(min(height * 0.78, bottom + title_body_offset))
                click_reason = "estimated card body point below readable pass-family title anchor"
            else:
                click_y = round(max(height * 0.24, top - max(72.0, height * 0.10)))
                click_reason = "estimated card body point above readable title anchor"
            candidates.append({
                "product_name": product_name,
                "price_text": "",
                "relative_center": [click_x, click_y],
                "title_bbox": [left, top, right - left, bottom - top],
                "bbox": [left, top, right - left, bottom - top],
                "target_title_visible": True,
                "requires_detail_usd_verification": True,
                "click_point_reason": click_reason,
                "source": "visual_ocr_shop_title_anchor",
            })
    return candidates


def _visual_products_from_ocr_words(
    words: list[dict[str, Any]],
    *,
    image_size_value: tuple[int, int] | None,
    image_path: str,
    target_product_name: object = "",
) -> list[dict[str, Any]]:
    products = visual_gold_product_candidates_from_ocr_words(
        words,
        image_size_value=image_size_value,
        image_path=image_path,
        target_product_name=target_product_name,
    )
    products.extend(
        visual_shop_product_candidates_from_ocr_words(
            words,
            image_size_value=image_size_value,
            target_product_name=target_product_name,
        )
    )
    products.extend(
        visual_shop_product_title_anchor_candidates_from_ocr_words(
            words,
            image_size_value=image_size_value,
            target_product_name=target_product_name,
        )
    )
    return products


def _has_target_title_anchor_product(products: list[dict[str, Any]], target_product_name: object) -> bool:
    target_template = _target_title_template_text(target_product_name)
    if not target_template:
        return False
    for product in products:
        if product.get("source") != "visual_ocr_shop_title_anchor":
            continue
        if _target_title_template_text(product.get("product_name")) == target_template:
            return True
    return False


def _shop_column_from_ocr_words(
    words: list[dict[str, Any]],
    *,
    image_size_value: tuple[int, int] | None,
) -> dict[str, Any]:
    if not words or not image_size_value:
        return {"ok": False, "reason": "shop_title_ocr_inputs_unavailable"}
    width, height = image_size_value
    if width <= 0 or height <= 0:
        return {"ok": False, "reason": "shop_title_image_size_unavailable"}
    best: dict[str, Any] | None = None
    for word in words:
        text = str(word.get("text") or "").strip()
        if not text:
            continue
        normalized = normalize_shop_category(text)
        if normalized not in {slot[0] for slot in SHOP_CATEGORY_SLOTS}:
            continue
        left = int(word.get("left") or 0)
        top = int(word.get("top") or 0)
        word_width = int(word.get("width") or 0)
        word_height = int(word.get("height") or 0)
        confidence = float(word.get("confidence") or word.get("conf") or 0.0)
        center_x = left + word_width / 2.0
        if top > height * 0.42:
            continue
        if center_x < width * 0.28 or center_x > width * 0.72:
            continue
        score = confidence + word_width * 0.2 + word_height * 0.1
        if best is None or score > float(best.get("score") or 0.0):
            best = {
                "ok": True,
                "category": normalized,
                "label": next((label for key, label in SHOP_CATEGORY_SLOTS if key == normalized), text),
                "bbox": [left, top, word_width, word_height],
                "confidence": round(min(0.95, 0.55 + confidence / 250.0), 3),
                "reason": f"ocr shop title anchor: {text}",
                "score": score,
            }
    if best is None:
        return {"ok": False, "reason": "shop_title_not_found_in_ocr"}
    best.pop("score", None)
    return best


def enrich_metadata_with_ocr(metadata: dict[str, Any], *, target_product_name: object = "") -> dict[str, Any]:
    metadata = normalize_metadata_paths(metadata)
    image_path = str(metadata.get("image_path") or "")
    if not image_path:
        return metadata
    needs_ocr = not (metadata.get("products") or metadata.get("ocr_text"))
    if not needs_ocr:
        if not metadata.get("shop_column") and has_left_category_rail(image_path):
            selected_category = selected_shop_category_from_image(image_path)
            if selected_category.get("ok"):
                metadata["shop_column"] = str(selected_category.get("category") or "")
                metadata["selected_column"] = str(selected_category.get("label") or "")
                metadata["shop_category_selection"] = selected_category
        return metadata
    words = ocr_words_from_image(image_path)
    if not words:
        _append_blocker(metadata, _rapidocr_failure())
    size = image_size(image_path)
    if size:
        metadata["image_size"] = [size[0], size[1]]
    products: list[dict[str, Any]] = []
    if not looks_like_steam_checkout_frame(image_path):
        products = _visual_products_from_ocr_words(
            words,
            image_size_value=size,
            image_path=image_path,
            target_product_name=target_product_name,
        )
    secondary_focus_words: list[dict[str, Any]] = []
    if target_product_name and not _has_target_title_anchor_product(products, target_product_name):
        secondary_focus_words = _target_weak_evidence_words(words, target_product_name, image_size_value=size)
    if has_left_category_rail(image_path) and secondary_focus_words:
        words.extend(store_title_ocr_words_from_image(image_path, focus_words=secondary_focus_words))
        if not looks_like_steam_checkout_frame(image_path):
            products = _visual_products_from_ocr_words(
                words,
                image_size_value=size,
                image_path=image_path,
                target_product_name=target_product_name,
            )
    try:
        metadata["ocr_words"] = words
        metadata["ocr_text"] = " ".join(str(word.get("text") or "") for word in words).strip()
    except Exception as exc:
        _append_blocker(metadata, f"OCR unavailable: {exc}")
    if not metadata.get("shop_column"):
        shop_title_category = _shop_column_from_ocr_words(words, image_size_value=size)
        if shop_title_category.get("ok"):
            metadata["shop_column"] = str(shop_title_category.get("category") or "")
            metadata["selected_column"] = str(shop_title_category.get("label") or "")
            metadata["shop_category_selection"] = shop_title_category
    if products:
        metadata["products"] = products
        metadata["visual_product_anchor_method"] = "ocr_observed_title_usd_card"
    variants = visual_detail_variant_candidates_from_ocr_words(words, image_size_value=size)
    if variants:
        metadata["product_variants"] = variants
    if not metadata.get("shop_column") and has_left_category_rail(image_path):
        selected_category = selected_shop_category_from_image(image_path)
        if selected_category.get("ok"):
            metadata["shop_column"] = str(selected_category.get("category") or "")
            metadata["selected_column"] = str(selected_category.get("label") or "")
            metadata["shop_category_selection"] = selected_category
    return metadata


def metadata_has_usd_price_marker(metadata: dict[str, Any]) -> bool:
    fields = [
        metadata.get("ocr_text"),
        metadata.get("price_text"),
        metadata.get("usd_price"),
        metadata.get("price_usd"),
        metadata.get("product_name"),
    ]
    for key in ("products", "product_variants"):
        value = metadata.get(key)
        if isinstance(value, list):
            fields.extend(json.dumps(item, ensure_ascii=False) for item in value if isinstance(item, dict))
    return "$" in " ".join(str(field) for field in fields if field is not None)


def metadata_rejected_visual_detail_without_usd(metadata: dict[str, Any]) -> bool:
    blockers = metadata.get("blockers")
    if not isinstance(blockers, list):
        return False
    return any("missing USD price marker" in str(blocker) for blocker in blockers)


def metadata_has_shop_category_title(metadata: dict[str, Any]) -> bool:
    if str(metadata.get("shop_column") or "").strip() or str(metadata.get("selected_column") or "").strip():
        return True
    text = " ".join(str(metadata.get(key) or "") for key in ("ocr_text", "note", "product_name", "price_text")).lower()
    return any(token in text for token in ("当红爆款", "优惠", "单人优惠", "资源", "坦克", "金币", "电竞", "高级账号", "集装箱", "涂装"))


def metadata_has_weak_page_fallback(metadata: dict[str, Any]) -> bool:
    inference = metadata.get("screen_inference")
    if not isinstance(inference, dict):
        return False
    return str(inference.get("method") or "").strip() == "window_capture_fallback"


def infer_page_type(metadata: dict[str, Any]) -> dict[str, Any]:
    metadata = normalize_metadata_paths(metadata)
    image_path = str(metadata.get("image_path") or "")
    provided_page_type = _page_type_value(metadata)
    if provided_page_type != "unknown":
        if provided_page_type == "product_detail_page" and looks_like_product_detail_frame(image_path) and not metadata_has_usd_price_marker(metadata):
            _set_page_type(metadata, "unknown")
            metadata.setdefault("blockers", []).append("visual product detail frame rejected: missing USD price marker")
        elif provided_page_type == "lobby_page" and metadata_has_weak_page_fallback(metadata):
            _set_page_type(metadata, "unknown")
            metadata.pop("screen_inference", None)
        else:
            return _set_page_type(metadata, provided_page_type)
    text = " ".join(str(metadata.get(key) or "") for key in ("ocr_text", "note", "product_name", "price_text"))
    if text.strip():
        recognizer = load_module(RECOGNIZER_PATH, "steam_wotb_screen_recognizer_for_store_page_runner")
        inferred_page_type, confidence, anchors = recognizer.classify_text(text)
        if inferred_page_type == "loading_page" and confidence >= 0.5:
            _set_page_type(metadata, "loading_page")
            metadata["screen_inference"] = {"method": "ocr_keywords", "confidence": confidence, "anchors": anchors}
            return metadata
    if looks_like_profile_frame(image_path):
        _set_page_type(metadata, "profile_page")
        metadata["screen_inference"] = {"method": "visual_profile_frame", "confidence": 0.62, "anchors": ["profile_header", "profile_stats"]}
        return metadata
    if looks_like_steam_checkout_frame(image_path):
        _set_page_type(metadata, "payment_page")
        metadata["screen_inference"] = {"method": "visual_steam_checkout_frame", "confidence": 0.65, "anchors": ["steam_browser_toolbar", "steam_blue_checkout_panel"]}
        return metadata
    if looks_like_product_detail_frame(image_path):
        if not metadata_has_usd_price_marker(metadata):
            metadata.setdefault("blockers", []).append("visual product detail frame rejected: missing USD price marker")
        else:
            _set_page_type(metadata, "product_detail_page")
            metadata["screen_inference"] = {"method": "visual_product_detail_frame", "confidence": 0.68, "anchors": ["green_buy_button", "dark_product_panel", "usd_price_marker"]}
            return metadata
    if looks_like_news_popup_frame(image_path):
        _set_page_type(metadata, "news_popup")
        metadata["screen_inference"] = {
            "method": "visual_news_popup_frame",
            "confidence": 0.78,
            "anchors": ["top_left_close_x", "bottom_right_green_cta", "promo_text_block", "pagination_dots"],
        }
        return metadata
    if looks_like_product_offer_frame(image_path):
        _set_page_type(metadata, "product_detail_page")
        metadata["screen_inference"] = {
            "method": "visual_product_offer_frame",
            "confidence": 0.74,
            "anchors": ["top_left_close_x", "bottom_right_green_cta", "promo_text_block", "no_pagination_dots"],
        }
        return metadata
    if looks_like_green_confirm_popup_frame(image_path):
        _set_page_type(metadata, "task_popup")
        metadata["screen_inference"] = {
            "method": "visual_green_confirm_popup_frame",
            "confidence": 0.77,
            "anchors": ["center_green_confirm_button", "dark_reward_overlay", "center_bright_reward_text"],
        }
        return metadata
    if looks_like_loading_frame(image_path):
        _set_page_type(metadata, "loading_page")
        metadata["screen_inference"] = {"method": "visual_loading_frame", "confidence": 0.64, "anchors": ["center_loading_text", "sync_emblem", "no_action_controls"]}
        return metadata
    if training_room_visible(image_path):
        _set_page_type(metadata, "training_room_page")
        metadata["screen_inference"] = {"method": "visual_training_room", "confidence": 0.75, "anchors": ["training_room_green_button", "team_columns"]}
        return metadata
    if looks_like_store_frame(image_path) and metadata_has_shop_category_title(metadata):
        _set_page_type(metadata, "shop_page")
        metadata["screen_inference"] = {"method": "visual_store_frame", "confidence": 0.78, "anchors": ["left_category_rail", "shop_category_title"]}
        return metadata
    if looks_like_login_frame(image_path):
        _set_page_type(metadata, "login_page")
        metadata["screen_inference"] = {"method": "visual_login_frame", "confidence": 0.7, "anchors": ["credential_fields", "green_login_button", "server_status"]}
        return metadata
    if steam_cancel_transaction_dialog_visible(metadata):
        _set_page_type(metadata, "payment_page")
        metadata["screen_inference"] = {"method": "ocr_steam_cancel_transaction_dialog", "confidence": 0.75, "anchors": ["cancel_transaction", "continue_transaction"]}
        return metadata
    if text.strip():
        recognizer = load_module(RECOGNIZER_PATH, "steam_wotb_screen_recognizer_for_store_page_runner")
        inferred_page_type, confidence, anchors = recognizer.classify_text(text)
        if inferred_page_type != "unknown" and confidence >= 0.5:
            if inferred_page_type == "shop_page" and not (looks_like_store_frame(image_path) and metadata_has_shop_category_title(metadata)):
                return metadata
            _set_page_type(metadata, inferred_page_type)
            metadata["screen_inference"] = {"method": "ocr_keywords", "confidence": confidence, "anchors": anchors}
            return metadata
    if looks_like_lobby_frame(image_path):
        _set_page_type(metadata, "lobby_page")
        metadata["screen_inference"] = {"method": "visual_lobby_frame", "confidence": 0.68, "anchors": ["orange_battle_button", "left_feature_rail", "bottom_tank_carousel"]}
        return metadata
    # Conservative visual fallback for captured in-game garage/lobby: a Blitz
    # window with no store/payment/product anchors should only be allowed to
    # open the non-payment shop cart, never to select a product.
    if metadata.get("image_path") and metadata.get("window_rect"):
        _set_page_type(metadata, "lobby_page")
        metadata["screen_inference"] = {"method": "window_capture_fallback", "confidence": 0.35, "anchors": ["blitz_window"]}
    return metadata

def capture_current_page(output_dir: Path) -> dict[str, Any]:
    capture_module = _load_capture_sample_module()
    metadata = capture_module.capture_page_sample(
        page_type="unknown",
        output_dir=output_dir,
        window_title_keyword="Blitz",
        note="qqma_runner_store_page_observation",
    )
    if not bool(metadata.get("ok")):
        raise RuntimeError("capture failed")
    return metadata


def absolute_point(metadata: dict[str, Any], relative_point: list[int] | None) -> list[int] | None:
    if not relative_point:
        return None
    rect = metadata.get("window_rect")
    if isinstance(rect, list) and len(rect) >= 2:
        return [int(rect[0]) + int(relative_point[0]), int(rect[1]) + int(relative_point[1])]
    return None


def window_rect_size(rect: object) -> tuple[int, int, int, int] | None:
    if not isinstance(rect, list) or len(rect) < 4:
        return None
    try:
        left = int(rect[0])
        top = int(rect[1])
        width = int(rect[2])
        height = int(rect[3])
    except (TypeError, ValueError):
        return None
    if width <= 0 or height <= 0:
        return None
    return left, top, width, height


def execution_absolute_point(metadata: dict[str, Any], relative_point: list[int] | None, hwnd: int | None = None) -> list[int] | None:
    point = absolute_point(metadata, relative_point)
    if not relative_point:
        return point
    size = image_size(str(metadata.get("image_path") or ""))
    if not size:
        return point
    rect_size = window_rect_size(metadata.get("window_rect"))
    if rect_size:
        try:
            window_left, window_top, window_width, window_height = rect_size
            if abs(int(size[0]) - window_width) <= 3 and abs(int(size[1]) - window_height) <= 3:
                return point
            image_width, image_height = max(1, int(size[0])), max(1, int(size[1]))
            return [
                window_left + round(int(relative_point[0]) * window_width / image_width),
                window_top + round(int(relative_point[1]) * window_height / image_height),
            ]
        except (TypeError, ValueError):
            pass
    if not hwnd:
        return point
    try:
        import win32gui

        client_rect = win32gui.GetClientRect(hwnd)
        client_width = max(1, int(client_rect[2]) - int(client_rect[0]))
        client_height = max(1, int(client_rect[3]) - int(client_rect[1]))
        image_width, image_height = max(1, int(size[0])), max(1, int(size[1]))
        client_point = (
            round(int(relative_point[0]) * client_width / image_width),
            round(int(relative_point[1]) * client_height / image_height),
        )
        screen_point = win32gui.ClientToScreen(hwnd, client_point)
        return [int(screen_point[0]), int(screen_point[1])]
    except Exception:
        return point


def click_point(point: list[int], hwnd: int | None = None) -> None:
    if platform.system().lower() != "windows":
        raise RuntimeError("execution requires Windows")
    import win32api
    import win32con
    import win32gui

    screen_point = (int(point[0]), int(point[1]))
    if hwnd:
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
    win32api.SetCursorPos((int(screen_point[0]), int(screen_point[1])))
    time.sleep(0.05)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.03)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    time.sleep(0.05)


def click_point_repeated(point: list[int], count: int, hwnd: int | None = None) -> None:
    for index in range(max(1, int(count))):
        click_point(point, hwnd=hwnd)
        if index + 1 < count:
            time.sleep(0.25)


def click_point_with_hover_delay(
    point: list[int],
    delay_seconds: float,
    hwnd: int | None = None,
) -> None:
    if platform.system().lower() != "windows":
        raise RuntimeError("execution requires Windows")
    import win32api
    import win32gui

    screen_point = (int(point[0]), int(point[1]))
    if hwnd:
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
    win32api.SetCursorPos(screen_point)
    time.sleep(max(0.0, float(delay_seconds)))
    click_point(point, hwnd=hwnd)


def press_escape(hwnd: int | None = None) -> None:
    if platform.system().lower() != "windows":
        raise RuntimeError("execution requires Windows")
    import win32api
    import win32con
    import win32gui

    if hwnd:
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
    win32api.keybd_event(win32con.VK_ESCAPE, 0, 0, 0)
    time.sleep(0.05)
    win32api.keybd_event(win32con.VK_ESCAPE, 0, win32con.KEYEVENTF_KEYUP, 0)


def press_page_down(hwnd: int | None = None, repeat: int = 1) -> None:
    if platform.system().lower() != "windows":
        raise RuntimeError("execution requires Windows")
    import win32api
    import win32con
    import win32gui

    if hwnd:
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
    for index in range(max(1, int(repeat))):
        win32api.keybd_event(win32con.VK_NEXT, 0, 0, 0)
        time.sleep(0.05)
        win32api.keybd_event(win32con.VK_NEXT, 0, win32con.KEYEVENTF_KEYUP, 0)
        if index + 1 < repeat:
            time.sleep(0.10)
    time.sleep(0.05)


def press_down_arrow(hwnd: int | None = None, repeat: int = 1) -> None:
    if platform.system().lower() != "windows":
        raise RuntimeError("execution requires Windows")
    import win32api
    import win32con
    import win32gui

    if hwnd:
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
    for index in range(max(1, int(repeat))):
        win32api.keybd_event(win32con.VK_DOWN, 0, 0, 0)
        time.sleep(0.03)
        win32api.keybd_event(win32con.VK_DOWN, 0, win32con.KEYEVENTF_KEYUP, 0)
        if index + 1 < repeat:
            time.sleep(0.04)
    time.sleep(0.05)


def drag_point(start: list[int], end: list[int], hwnd: int | None = None, *, steps: int = 14) -> None:
    if platform.system().lower() != "windows":
        raise RuntimeError("execution requires Windows")
    import win32api
    import win32con
    import win32gui

    if hwnd:
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
    sx, sy = int(start[0]), int(start[1])
    ex, ey = int(end[0]), int(end[1])
    win32api.SetCursorPos((sx, sy))
    time.sleep(0.08)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    for index in range(1, max(2, int(steps)) + 1):
        ratio = index / max(2, int(steps))
        win32api.SetCursorPos((round(sx + (ex - sx) * ratio), round(sy + (ey - sy) * ratio)))
        time.sleep(0.025)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    time.sleep(0.20)


def scroll_window(
    point: list[int],
    wheel_delta: int,
    hwnd: int | None = None,
    *,
    activate_window: bool = True,
    reposition_cursor: bool = True,
) -> None:
    if platform.system().lower() != "windows":
        raise RuntimeError("execution requires Windows")
    import win32api
    import win32con
    import win32gui

    if hwnd and activate_window:
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
    if reposition_cursor:
        win32api.SetCursorPos((int(point[0]), int(point[1])))
        time.sleep(SCROLL_CURSOR_SETTLE_SECONDS)
    remaining_delta = int(wheel_delta)
    step_sign = 1 if remaining_delta >= 0 else -1
    step_delta = SCROLL_WHEEL_STEP_DELTA * step_sign
    while remaining_delta:
        if abs(remaining_delta) <= SCROLL_WHEEL_STEP_DELTA:
            current_delta = remaining_delta
        else:
            current_delta = step_delta
        win32api.mouse_event(win32con.MOUSEEVENTF_WHEEL, 0, 0, int(current_delta), 0)
        remaining_delta -= current_delta
        if remaining_delta:
            time.sleep(SCROLL_WHEEL_STEP_DELAY_SECONDS)


def _normalized_reveal_ocr_text(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


def steam_checkout_scroll_thumb_center_y(image_path: str | None) -> float | None:
    path = local_artifact_path(image_path or "")
    if not path or not path.exists():
        return None
    try:
        from PIL import Image

        image = Image.open(path).convert("RGB")
        width, height = image.size
        rail = image.crop((round(width * 0.965), round(height * 0.18), round(width * 0.992), round(height * 0.95)))
        rows: list[int] = []
        for y in range(rail.height):
            row_matches = 0
            for x in range(rail.width):
                red, green, blue = rail.getpixel((x, y))
                if 105 <= red <= 220 and abs(red - green) <= 18 and abs(red - blue) <= 18:
                    row_matches += 1
            if row_matches >= max(2, rail.width // 4):
                rows.append(y)
        if not rows:
            return None
        groups: list[list[int]] = []
        current = [rows[0]]
        for y in rows[1:]:
            if y - current[-1] <= 2:
                current.append(y)
            else:
                groups.append(current)
                current = [y]
        groups.append(current)
        groups = [group for group in groups if len(group) >= 12]
        if not groups:
            return None
        best = max(groups, key=len)
        center_y = (best[0] + best[-1]) / 2.0
        return round((round(height * 0.18) + center_y) / max(height, 1), 4)
    except Exception:
        return None


def payment_reveal_movement_report(
    before_metadata: dict[str, Any],
    after_metadata: dict[str, Any],
) -> dict[str, Any]:
    before_thumb = steam_checkout_scroll_thumb_center_y(str(before_metadata.get("image_path") or before_metadata.get("screenshot_path") or ""))
    after_thumb = steam_checkout_scroll_thumb_center_y(str(after_metadata.get("image_path") or after_metadata.get("screenshot_path") or ""))
    before_text = _normalized_reveal_ocr_text(str(before_metadata.get("ocr_text") or ""))
    after_text = _normalized_reveal_ocr_text(str(after_metadata.get("ocr_text") or ""))
    thumb_shift = None if before_thumb is None or after_thumb is None else round(after_thumb - before_thumb, 4)
    ocr_changed = bool(after_text) and after_text != before_text
    movement_verified = bool(
        (thumb_shift is not None and abs(thumb_shift) >= 0.01)
        or (
            ocr_changed
            and _page_type_value(after_metadata, default="") == "payment_page"
            and len(after_text) >= max(len(before_text), 40)
        )
    )
    return {
        "movement_verified": movement_verified,
        "movement_signal": "scroll_thumb_shift" if thumb_shift is not None and abs(thumb_shift) >= 0.01 else ("ocr_shift" if ocr_changed else "none"),
        "scroll_thumb_before": before_thumb,
        "scroll_thumb_after": after_thumb,
        "scroll_thumb_shift": thumb_shift,
        "ocr_changed": ocr_changed,
        "before_page_type": _page_type_value(before_metadata),
        "after_page_type": _page_type_value(after_metadata),
    }


def _visual_pixel_components(
    image: Any,
    bounds: tuple[int, int, int, int],
    predicate: Any,
) -> list[dict[str, Any]]:
    left, top, right, bottom = bounds
    pixels = image.load()
    pending = {
        (x, y)
        for y in range(max(0, top), min(image.height, bottom))
        for x in range(max(0, left), min(image.width, right))
        if predicate(*pixels[x, y])
    }
    components: list[dict[str, Any]] = []
    while pending:
        seed = pending.pop()
        stack = [seed]
        points = [seed]
        while stack:
            point_x, point_y = stack.pop()
            for delta_x in (-1, 0, 1):
                for delta_y in (-1, 0, 1):
                    neighbor = (point_x + delta_x, point_y + delta_y)
                    if neighbor not in pending:
                        continue
                    pending.remove(neighbor)
                    stack.append(neighbor)
                    points.append(neighbor)
        xs = [point[0] for point in points]
        ys = [point[1] for point in points]
        components.append({
            "area": len(points),
            "left": min(xs),
            "top": min(ys),
            "width": max(xs) - min(xs) + 1,
            "height": max(ys) - min(ys) + 1,
        })
    return components


def visual_settings_gear_point(metadata: dict[str, Any]) -> list[int] | None:
    image_path = str(metadata.get("image_path") or "")
    try:
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
    except Exception:
        return None
    components = _visual_pixel_components(
        image,
        (0, round(image.height * 0.70), min(140, round(image.width * 0.10)), round(image.height * 0.96)),
        lambda red, green, blue: min(red, green, blue) >= 120 and max(red, green, blue) - min(red, green, blue) <= 55,
    )
    def is_gear_shape(component: dict[str, int]) -> bool:
        width = component["width"]
        height = component["height"]
        standard = (
            35 <= width <= 60
            and 35 <= height <= 60
            and max(width, height) <= min(width, height) * 1.3
        )
        # The fresh 1816x1290 post-scroll capture renders the real gear as a
        # slightly wider connected ring (63x54), unlike the upper training
        # target. Relax shape bounds only in the expected bottom rail band.
        bottom_band = component["top"] >= round(image.height * 0.88)
        relaxed_bottom = (
            bottom_band
            and 35 <= width <= 70
            and 35 <= height <= 70
            and max(width, height) <= min(width, height) * 1.5
        )
        return standard or relaxed_bottom

    candidates = [
        component
        for component in components
        if component["area"] >= 500 and is_gear_shape(component)
    ]
    if not candidates:
        return None
    # Post-scroll frames may contain a larger training-room icon above the
    # actual gear. The bottom-most qualifying rail component is the gear; use
    # area only to break ties among components at the same vertical position.
    best = max(candidates, key=lambda component: (component["top"], component["top"] + component["height"], component["area"]))
    return [
        round(best["left"] + (best["width"] - 1) / 2),
        round(best["top"] + (best["height"] - 1) / 2),
    ]


def visual_disconnect_button_point(metadata: dict[str, Any]) -> list[int] | None:
    image_path = str(metadata.get("image_path") or "")
    try:
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
    except Exception:
        return None
    components = _visual_pixel_components(
        image,
        (round(image.width * 0.55), round(image.height * 0.35), round(image.width * 0.90), round(image.height * 0.70)),
        lambda red, green, blue: red >= 130 and red > green * 1.5 and red > blue * 1.5 and green < 120,
    )
    candidates = [
        component
        for component in components
        if component["area"] >= 2000
        and component["width"] >= image.width * 0.12
        and component["height"] >= image.height * 0.03
    ]
    if not candidates:
        return None
    best = max(candidates, key=lambda component: component["area"])
    return [
        round(best["left"] + (best["width"] - 1) / 2),
        round(best["top"] + (best["height"] - 1) / 2),
    ]


def default_logout_point(name: str, size: tuple[int, int] | None) -> list[int] | None:
    if not size:
        return None
    width, height = size
    left_rail_width = min(width, GAME_LOGOUT_LEFT_RAIL_MAX_WIDTH)
    defaults = {
        "garage_back_arrow": [round(min(left_rail_width * 0.046, 76)), round(min(height * 0.085, 121))],
        "left_rail_scroll_start": [round(left_rail_width * 0.049), round(height * 0.820)],
        "left_rail_scroll_end": [round(left_rail_width * 0.049), round(height * 0.550)],
        "settings_gear": [round(left_rail_width * 0.050), round(height * 0.923)],
        "disconnect_button": [round(width * 0.825), round(height * 0.645)],
    }
    return defaults.get(name)


def point_from_decision(decision: dict[str, Any], name: str, size: tuple[int, int] | None) -> list[int] | None:
    value = decision.get(name)
    if isinstance(value, list) and len(value) == 2:
        try:
            return [int(round(float(value[0]))), int(round(float(value[1])))]
        except (TypeError, ValueError):
            return None
    return default_logout_point(name, size)


def product_detail_back_point(size: tuple[int, int] | None) -> list[int] | None:
    if not size:
        return None
    width, height = size
    x_ratio, y_ratio = PRODUCT_DETAIL_BACK_POINT_RATIO
    return [round(width * x_ratio), round(height * y_ratio)]


def garage_home_visible(metadata: dict[str, Any]) -> bool:
    path = str(metadata.get("image_path") or "")
    if not path:
        return False
    if training_room_visible(path):
        return False
    try:
        from PIL import Image

        image = Image.open(path).convert("RGB")
    except Exception:
        return False
    width, height = image.size
    x0, x1 = round(width * 0.38), round(width * 0.62)
    y0, y1 = round(height * 0.10), round(height * 0.23)
    orange_pixels = 0
    for y in range(y0, y1, 4):
        for x in range(x0, x1, 4):
            r, g, b = image.getpixel((x, y))
            if r > 180 and 70 < g < 180 and b < 80:
                orange_pixels += 1
    return orange_pixels >= 800


def training_room_visible(image_path: str | None) -> bool:
    if not image_path:
        return False
    try:
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
    except Exception:
        return False
    width, height = image.size
    x0, x1 = round(width * 0.78), round(width * 0.99)
    y0, y1 = round(height * 0.04), round(height * 0.16)
    green_pixels = 0
    total_samples = 0
    for y in range(y0, y1, 3):
        for x in range(x0, x1, 3):
            r, g, b = image.getpixel((x, y))
            total_samples += 1
            if g > 80 and g > r + 20 and g > b + 20:
                green_pixels += 1
    if total_samples <= 0:
        return False
    green_ratio = green_pixels / float(total_samples)
    return green_pixels >= 700 and green_ratio >= 0.28


def steam_checkout_back_point(size: tuple[int, int] | None) -> list[int] | None:
    if not size:
        return None
    width, height = size
    x_ratio, y_ratio = STEAM_CHECKOUT_BACK_POINT_RATIO
    return [round(width * x_ratio), round(height * y_ratio)]


def steam_checkout_close_point(size: tuple[int, int] | None) -> list[int] | None:
    """Return the Steam checkout panel X, not the browser-history back arrow."""
    if not size:
        return None
    width, height = size
    x_ratio, y_ratio = STEAM_CHECKOUT_CLOSE_POINT_RATIO
    return [round(width * x_ratio), round(height * y_ratio)]


def steam_checkout_escape_anchor_point(size: tuple[int, int] | None) -> list[int] | None:
    if not size:
        return None
    width, height = size
    x_ratio, y_ratio = STEAM_CHECKOUT_ESCAPE_ANCHOR_RATIO
    return [round(width * x_ratio), round(height * y_ratio)]


def steam_cancel_transaction_button_point(size: tuple[int, int] | None) -> list[int] | None:
    if not size:
        return None
    width, height = size
    x_ratio, y_ratio = STEAM_CANCEL_TRANSACTION_BUTTON_RATIO
    return [round(width * x_ratio), round(height * y_ratio)]


def post_buy_payment_reveal_point(size: tuple[int, int] | None) -> list[int] | None:
    if not size:
        return None
    width, height = size
    x_ratio, y_ratio = POST_BUY_PAYMENT_REVEAL_POINT_RATIO
    return [round(width * x_ratio), round(height * y_ratio)]


def move_cursor_only(
    point: list[int],
    hwnd: int | None = None,
    *,
    activate_window: bool = False,
) -> None:
    if platform.system().lower() != "windows":
        raise RuntimeError("execution requires Windows")
    import win32api
    import win32gui

    if hwnd and activate_window:
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
    win32api.SetCursorPos((int(point[0]), int(point[1])))
    time.sleep(SCROLL_CURSOR_SETTLE_SECONDS)


def capture_output_dir_from_metadata(metadata: dict[str, Any]) -> Path:
    for key in ("image_path", "screenshot_path", "metadata_path"):
        path = local_artifact_path(str(metadata.get(key) or ""))
        if path:
            return path.parent if path.suffix else path
    return ROOT / "artifacts" / "qqma_recharge_runs" / "store_scans"


def capture_current_page_like(metadata: dict[str, Any], *, enrich_with_ocr: bool = True) -> dict[str, Any]:
    wait_pre_capture_stabilize(POST_ACTION_OBSERVE_STABILIZE_SECONDS, sleep_fn=time.sleep)
    captured = capture_current_page(capture_output_dir_from_metadata(metadata))
    return qqma_owned_page_metadata(enrich_metadata_with_ocr(captured) if enrich_with_ocr else captured)


def _capture_logout_frame(metadata: dict[str, Any]) -> dict[str, Any]:
    try:
        return capture_current_page_like(metadata)
    except RuntimeError:
        # Unit tests run on the non-Windows host without a live Blitz window;
        # the real Windows path must still surface capture failures.
        if platform.system().lower() == "windows":
            raise
        return dict(metadata)


def _logout_runtime_fallback_point(
    name: str,
    *metadata_candidates: dict[str, Any],
) -> list[int] | None:
    for candidate in metadata_candidates:
        size = image_size(str(candidate.get("image_path") or candidate.get("screenshot_path") or ""))
        if not size:
            rect = window_rect_size(candidate.get("window_rect"))
            size = (rect[2], rect[3]) if rect else None
        point = default_logout_point(name, size)
        if point:
            return point
    return None


def _logout_capture_path(metadata: dict[str, Any], *keys: str) -> str:
    return str(next((metadata.get(key) for key in keys if metadata.get(key)), "") or "")


def execute_game_logout_rail_sequence(
    metadata: dict[str, Any],
    decision: dict[str, Any],
    hwnd: int | None = None,
) -> dict[str, Any]:
    points = logout_sequence_points(decision, metadata)
    visible_disconnect_point = visual_disconnect_button_point(metadata)
    if visible_disconnect_point:
        disconnect_absolute = execution_absolute_point(metadata, visible_disconnect_point, hwnd=hwnd)
        if not disconnect_absolute:
            raise RuntimeError("visible disconnect button point missing absolute coordinates")
        click_point_repeated(disconnect_absolute, 1, hwnd=hwnd)
        return {
            "settings_gear": None,
            "settings_gear_absolute": None,
            "settings_gear_detection": "settings_already_visible",
            "post_scroll_gear_capture_metadata_path": "",
            "post_scroll_gear_capture_screenshot_path": "",
            "post_scroll_gear_detection_source": "not_required_settings_already_visible",
            "disconnect_button": visible_disconnect_point,
            "disconnect_button_absolute": disconnect_absolute,
            "disconnect_button_detection": "visual_red_settings_button",
            "settings_capture_metadata_path": _logout_capture_path(metadata, "metadata_path"),
            "settings_capture_screenshot_path": _logout_capture_path(metadata, "image_path", "screenshot_path"),
        }
    absolute_points = {name: execution_absolute_point(metadata, point, hwnd=hwnd) for name, point in points.items()}
    required_points = ("left_rail_scroll_start", "left_rail_scroll_end", "disconnect_button")
    if not all(absolute_points.get(name) for name in required_points):
        raise RuntimeError("window_rect missing for logout rail/settings sequence")
    for _ in range(GAME_LOGOUT_LEFT_RAIL_SCROLL_REPEATS):
        drag_point(
            absolute_points["left_rail_scroll_start"] or [],
            absolute_points["left_rail_scroll_end"] or [],
            hwnd=hwnd,
        )
        time.sleep(GAME_LOGOUT_LEFT_RAIL_SCROLL_DELAY_SECONDS)

    # The pre-scroll garage frame can contain a visually similar training-room
    # icon.  Only the fresh frame captured after both rail drags may supply the
    # settings gear point.
    post_scroll_capture = _capture_logout_frame(metadata)
    post_scroll_visual_settings_point = visual_settings_gear_point(post_scroll_capture)
    post_scroll_gear_source = "visual_post_scroll_frame"
    if post_scroll_visual_settings_point:
        settings_gear_point = post_scroll_visual_settings_point
    else:
        settings_gear_point = _logout_runtime_fallback_point("settings_gear", post_scroll_capture, metadata)
        post_scroll_gear_source = "runtime_proportional_fallback"
    settings_gear_absolute = execution_absolute_point(post_scroll_capture, settings_gear_point, hwnd=hwnd)
    if not settings_gear_absolute:
        raise RuntimeError("settings gear point missing after left rail scroll")
    click_point_repeated(settings_gear_absolute, 1, hwnd=hwnd)

    time.sleep(GAME_LOGOUT_SETTINGS_STABILIZE_SECONDS)
    settings_capture = _capture_logout_frame(post_scroll_capture)
    visual_disconnect_point = visual_disconnect_button_point(settings_capture)
    disconnect_detection = "visual_red_settings_button" if visual_disconnect_point else "proportional_fallback"
    if visual_disconnect_point:
        disconnect_point = visual_disconnect_point
    else:
        disconnect_point = _logout_runtime_fallback_point("disconnect_button", settings_capture, post_scroll_capture, metadata)
    disconnect_absolute = execution_absolute_point(settings_capture, disconnect_point, hwnd=hwnd)
    if not disconnect_absolute:
        raise RuntimeError("disconnect button point missing after settings transition")
    click_point_repeated(disconnect_absolute, 1, hwnd=hwnd)
    return {
        "settings_gear": settings_gear_point,
        "settings_gear_absolute": settings_gear_absolute,
        "settings_gear_detection": post_scroll_gear_source,
        "post_scroll_gear_capture_metadata_path": _logout_capture_path(post_scroll_capture, "metadata_path"),
        "post_scroll_gear_capture_screenshot_path": _logout_capture_path(post_scroll_capture, "image_path", "screenshot_path"),
        "post_scroll_gear_detection_source": post_scroll_gear_source,
        "disconnect_button": disconnect_point,
        "disconnect_button_absolute": disconnect_absolute,
        "disconnect_button_detection": disconnect_detection,
        "settings_capture_metadata_path": _logout_capture_path(settings_capture, "metadata_path"),
        "settings_capture_screenshot_path": _logout_capture_path(settings_capture, "image_path", "screenshot_path"),
    }


def perform_post_checkout_reveal(
    payload: dict[str, Any],
    metadata: dict[str, Any],
    relative_point: list[int] | None,
    hwnd: int | None,
    *,
    payload_key: str,
) -> None:
    metadata = _normalize_page_type_owner(metadata)
    reveal_decision = default_payment_page_scroll_decision(
        metadata,
        wheel_delta=PAYMENT_AUTHORIZE_REVEAL_WHEEL_DELTA,
        precise_scroll=True,
        reason="runner-owned first Steam reveal uses the canonical payment-page bounded scroll contract",
    )
    focus_relative_point = post_buy_payment_reveal_point(image_size(str(metadata.get("image_path") or "")))
    payload[payload_key] = {
        "wheel_delta": int(reveal_decision.get("wheel_delta") or PAYMENT_AUTHORIZE_REVEAL_WHEEL_DELTA),
        "delay_seconds": POST_BUY_PAYMENT_REVEAL_DELAY_SECONDS,
        "post_action_observe_delay_seconds": POST_ACTION_OBSERVE_STABILIZE_SECONDS,
        "execution_owner": "runner_same_operation",
        "reason": "after an in-game product-detail purchase action opens Steam checkout, wait 3 seconds, do one canonical payment-page bounded scroll contract reveal, then recapture the current Steam screenshot for QQMA-native visual verification",
        "qqma_visual_handoff": "runner stops after the reveal and returns the fresh Steam screenshot so QQMA can verify product name, USD price, and the authorize button directly from the image",
        "input_method": "mouse_wheel",
        "window_activation": "shared_with_scroll_store",
        "pre_scroll_click": "canonical_payment_page_scroll_origin_single_left_click",
        "focus_relative_point": focus_relative_point,
        "cursor_recenter_policy": "move pointer to runner-owned payment reveal origin before the first reveal scroll",
        "precise_scroll": bool(reveal_decision.get("precise_scroll") is True),
        "attempt_index": 0,
    }
    wait_post_action_stabilize(POST_BUY_PAYMENT_REVEAL_DELAY_SECONDS, sleep_fn=time.sleep)
    if hwnd:
        focus_absolute_point = execution_absolute_point(metadata, focus_relative_point, hwnd=hwnd)
        if focus_absolute_point:
            click_point_repeated(focus_absolute_point, 1, hwnd=hwnd)
            scroll_window(focus_absolute_point, int(payload[payload_key]["wheel_delta"]), hwnd=hwnd)
        post_reveal = capture_current_page_like(metadata, enrich_with_ocr=False)
        payload[payload_key].update(payment_reveal_movement_report(metadata, post_reveal))
        payload[payload_key]["executed"] = True
        payload[payload_key]["page_type"] = _page_type_value(post_reveal)
        payload[payload_key]["screenshot_path"] = str(post_reveal.get("image_path") or "")
        payload[payload_key]["metadata_path"] = str(post_reveal.get("metadata_path") or "")
    else:
        payload[payload_key]["executed"] = False
        payload[payload_key].update(payment_reveal_movement_report(metadata, metadata))
        payload[payload_key]["page_type"] = _page_type_value(metadata)
        payload[payload_key]["screenshot_path"] = str(metadata.get("image_path") or "")
        payload[payload_key]["metadata_path"] = str(metadata.get("metadata_path") or "")


def perform_same_operation_post_checkout_reveal(
    payload: dict[str, Any],
    metadata: dict[str, Any],
    relative_point: list[int] | None,
    hwnd: int | None,
    *,
    payload_key: str,
) -> None:
    metadata = _normalize_page_type_owner(metadata)
    reveal_decision = default_payment_page_scroll_decision(
        metadata,
        wheel_delta=PAYMENT_AUTHORIZE_REVEAL_WHEEL_DELTA,
        precise_scroll=True,
        reason="runner same-operation Steam reveal uses the canonical payment-page bounded scroll contract without an extra pre-scroll click",
    )
    size = image_size(str(metadata.get("image_path") or ""))
    focus_relative_point = steam_checkout_escape_anchor_point(size) or relative_point
    payload[payload_key] = {
        "wheel_delta": int(reveal_decision.get("wheel_delta") or PAYMENT_AUTHORIZE_REVEAL_WHEEL_DELTA),
        "delay_seconds": POST_BUY_PAYMENT_REVEAL_DELAY_SECONDS,
        "post_action_observe_delay_seconds": POST_ACTION_OBSERVE_STABILIZE_SECONDS,
        "execution_owner": "runner_same_operation",
        "reason": "same-operation Steam reveal waits 3 seconds, performs one bounded payment-page scroll, then recaptures the current Steam screenshot for QQMA-native verification",
        "qqma_visual_handoff": "runner stops after the reveal and returns the fresh Steam screenshot so QQMA can verify product name, USD price, and the authorize button directly from the image",
        "input_method": "mouse_wheel",
        "window_activation": "shared_with_scroll_store",
        "pre_scroll_click": "none",
        "focus_relative_point": focus_relative_point,
        "cursor_recenter_policy": "move pointer to runner-owned payment reveal origin before the first reveal scroll",
        "precise_scroll": bool(reveal_decision.get("precise_scroll") is True),
        "attempt_index": 0,
    }
    wait_post_action_stabilize(POST_BUY_PAYMENT_REVEAL_DELAY_SECONDS, sleep_fn=time.sleep)
    if hwnd:
        focus_absolute_point = execution_absolute_point(metadata, focus_relative_point, hwnd=hwnd)
        if focus_absolute_point:
            scroll_window(focus_absolute_point, int(payload[payload_key]["wheel_delta"]), hwnd=hwnd)
        post_reveal = capture_current_page_like(metadata, enrich_with_ocr=False)
        payload[payload_key].update(payment_reveal_movement_report(metadata, post_reveal))
        payload[payload_key]["executed"] = True
        payload[payload_key]["page_type"] = _page_type_value(post_reveal)
        payload[payload_key]["screenshot_path"] = str(post_reveal.get("image_path") or "")
        payload[payload_key]["metadata_path"] = str(post_reveal.get("metadata_path") or "")
    else:
        payload[payload_key]["executed"] = False
        payload[payload_key].update(payment_reveal_movement_report(metadata, metadata))
        payload[payload_key]["page_type"] = _page_type_value(metadata)
        payload[payload_key]["screenshot_path"] = str(metadata.get("image_path") or "")
        payload[payload_key]["metadata_path"] = str(metadata.get("metadata_path") or "")


def coordinate_click_triggers_post_buy_payment_reveal(metadata: dict[str, Any], decision: dict[str, Any]) -> bool:
    return (
        str(decision.get("page_type") or "").strip() == "product_detail_page"
        and str(decision.get("target_type") or "").strip().lower() == "buy_button"
    )


def payment_page_backend_page_exit(command: dict[str, Any], decision: dict[str, Any]) -> bool:
    """Return whether the catalog backend, rather than QQMA, owns this exit."""
    if str(decision.get("target_type") or "").strip().lower() != "page_exit":
        return False
    routing = command.get("backend_routing")
    return isinstance(routing, dict) and str(routing.get("target_type") or "").strip().lower() == "page_exit"


def payment_page_exit_snap(metadata: dict[str, Any]) -> tuple[list[int] | None, str]:
    """Choose only runner-owned Steam exit controls, never a model grid point."""
    size = image_size(str(metadata.get("image_path") or metadata.get("screenshot_path") or ""))
    if steam_cancel_transaction_dialog_visible(metadata):
        return steam_cancel_transaction_button_point(size), "steam_cancel_transaction_button_point"
    return steam_checkout_close_point(size), "steam_checkout_close_point"


def execute_game_logout_sequence(
    metadata: dict[str, Any],
    decision: dict[str, Any],
    hwnd: int | None = None,
    *,
    force_initial_back: bool = False,
    min_back_clicks: int = 0,
) -> dict[str, Any]:
    return execute_game_logout_rail_sequence(metadata, decision, hwnd=hwnd)


def dismiss_post_purchase_reward_popup_if_present(metadata: dict[str, Any], hwnd: int | None = None) -> dict[str, Any]:
    image_path = str(metadata.get("image_path") or "")
    if _page_type_value(metadata, default="").strip() != "task_popup" and not looks_like_green_confirm_popup_frame(image_path):
        return metadata
    metadata = infer_page_type(enrich_metadata_with_ocr(metadata))
    confirm_point = post_purchase_reward_confirm_relative_point(metadata)
    if confirm_point is None:
        return metadata
    absolute_point = execution_absolute_point(metadata, confirm_point, hwnd=hwnd)
    if not absolute_point:
        return metadata
    click_point_repeated(absolute_point, 1, hwnd=hwnd)
    time.sleep(GAME_LOGOUT_BACK_CAPTURE_DELAY_SECONDS)
    return capture_current_page_like(metadata)


def steam_cancel_transaction_dialog_visible(metadata: dict[str, Any]) -> bool:
    text = " ".join(str(metadata.get(key) or "") for key in ("ocr_text", "text", "screen_text"))
    compact = re.sub(r"\s+", "", text)
    if "取消交易" in compact and ("继续交易" in compact or "确定要取消" in compact):
        return True
    return steam_cancel_transaction_dialog_visible_by_pixels(metadata)


def steam_cancel_transaction_dialog_visible_by_pixels(metadata: dict[str, Any]) -> bool:
    path = str(metadata.get("image_path") or "")
    if not path:
        return False
    try:
        from PIL import Image

        image = Image.open(path).convert("RGB")
    except Exception:
        return False
    width, height = image.size
    x0, x1 = round(width * 0.32), round(width * 0.52)
    y0, y1 = round(height * 0.53), round(height * 0.64)
    blue_pixels = 0
    dark_pixels = 0
    sample_step = 3
    for y in range(y0, y1, sample_step):
        for x in range(x0, x1, sample_step):
            r, g, b = image.getpixel((x, y))
            if 25 <= r <= 80 and 95 <= g <= 170 and 160 <= b <= 245:
                blue_pixels += 1
            if 30 <= r <= 90 and 35 <= g <= 100 and 45 <= b <= 120:
                dark_pixels += 1
    return blue_pixels >= 120 and dark_pixels >= 300


def logout_sequence_points(decision: dict[str, Any], metadata: dict[str, Any]) -> dict[str, list[int] | None]:
    size = image_size(str(metadata.get("image_path") or ""))
    return {
        "left_rail_scroll_start": default_logout_point("left_rail_scroll_start", size),
        "left_rail_scroll_end": default_logout_point("left_rail_scroll_end", size),
        "settings_gear": default_logout_point("settings_gear", size),
        "disconnect_button": default_logout_point("disconnect_button", size),
    }


def normalized_scroll_delta(decision: dict[str, Any], metadata: dict[str, Any]) -> int | None:
    value = decision.get("wheel_delta")
    if not isinstance(value, int):
        return None
    return int(value)


def focus_window(title: str | None) -> int | None:
    if platform.system().lower() != "windows" or not title:
        return None
    import win32con
    import win32gui

    target = title.lower()
    matches: list[int] = []

    def collect(hwnd: int, _: object) -> None:
        if not win32gui.IsWindowVisible(hwnd):
            return
        if target in win32gui.GetWindowText(hwnd).strip().lower():
            matches.append(hwnd)

    win32gui.EnumWindows(collect, None)
    if not matches:
        return None
    hwnd = matches[0]
    win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    win32gui.BringWindowToTop(hwnd)
    win32gui.SetWindowPos(
        hwnd,
        win32con.HWND_TOPMOST,
        0,
        0,
        0,
        0,
        win32con.SWP_NOMOVE | win32con.SWP_NOSIZE,
    )
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass
    win32gui.SetWindowPos(
        hwnd,
        win32con.HWND_NOTOPMOST,
        0,
        0,
        0,
        0,
        win32con.SWP_NOMOVE | win32con.SWP_NOSIZE,
    )
    return hwnd


def visual_decision(command: dict[str, Any]) -> dict[str, Any]:
    decision = command.get("agent_decision") or command.get("visual_decision")
    return _normalize_page_type_owner(decision if isinstance(decision, dict) else {}, default="")


def normalize_select_product_decision(decision: dict[str, Any]) -> dict[str, Any]:
    # Product and price fields do not establish page semantics. Post-login page
    # type is an explicit current-frame model declaration and must be rejected
    # when omitted rather than synthesized from action contents.
    return _normalize_page_type_owner(decision, default="")
def decision_relative_point(decision: dict[str, Any], metadata: dict[str, Any] | None = None) -> list[int] | None:
    value = decision.get("relative_point") or decision.get("center") or decision.get("click_point")
    if isinstance(value, list) and len(value) == 2:
        try:
            x = float(value[0])
            y = float(value[1])
        except (TypeError, ValueError):
            return None
        if 0 < x <= 1 and 0 < y <= 1:
            size = image_size(str((metadata or {}).get("image_path") or ""))
            if size:
                return [round(size[0] * x), round(size[1] * y)]
        return [int(x), int(y)]
    grid_point = grid_cell_relative_point(
        decision.get("grid_json") or decision.get("visual_grid_json"),
        decision.get("grid_cell"),
    )
    if grid_point:
        return grid_point
    return None


def decision_screen_matches(
    decision: dict[str, Any],
    metadata: dict[str, Any],
    blockers: list[str],
    *,
    require_page_type: bool = False,
) -> None:
    expected_page_type = _page_type_value(decision, default="").strip()
    current_page_type = _page_type_value(metadata).strip()
    if not expected_page_type or expected_page_type == "unknown":
        if require_page_type:
            blockers.append("agent decision page_type missing")
        return
    inference = metadata.get("screen_inference") if isinstance(metadata.get("screen_inference"), dict) else {}
    if expected_page_type != current_page_type:
        _set_page_type(metadata, expected_page_type)
        metadata["page_type_owner"] = "qqma"
        metadata["screen_inference"] = {
            "method": "qqma_visual_decision",
            "confidence": 0.9,
            "anchors": [str(decision.get("reason") or "QQMA current-grid visual decision")],
            "previous": inference,
        }


def metadata_with_agent_candidate(metadata: dict[str, Any], decision: dict[str, Any]) -> dict[str, Any]:
    product_name = str(decision.get("product_name") or "").strip()
    price_text = str(decision.get("price_text") or decision.get("price_usd") or "").strip()
    point = decision_relative_point(decision, metadata)
    page_marker = str(
        decision.get("purchase_page_marker")
        or decision.get("page_marker")
        or decision.get("variant_page_marker")
        or decision.get("switch_page_marker")
        or ""
    ).strip()
    has_switcher = any(
        decision.get(key) is True
        for key in ("has_purchase_page_switcher", "has_purchase_variant_switcher", "has_purchase_pages", "has_page_switcher")
    )
    title_visible = decision.get("target_title_visible") is True
    if not product_name or not point or (not price_text and not page_marker and not has_switcher and not title_visible):
        return metadata
    enriched = dict(metadata)
    products = list(enriched.get("products") or [])
    candidate = {"product_name": product_name, "price_text": price_text, "relative_center": point}
    if title_visible:
        candidate["target_title_visible"] = True
    if page_marker:
        candidate["purchase_page_marker"] = page_marker
    if has_switcher:
        candidate["has_purchase_page_switcher"] = True
    products.append(candidate)
    enriched["products"] = products
    return enriched


def plan_has_usd_match(payload: dict[str, Any]) -> bool:
    candidate = payload.get("matched_candidate")
    return isinstance(candidate, dict) and candidate.get("name_signal") is True and candidate.get("price_signal") is True


def points_near(left: list[int] | None, right: list[int] | None, *, tolerance: int = 96) -> bool:
    if not left or not right or len(left) != 2 or len(right) != 2:
        return False
    return abs(int(left[0]) - int(right[0])) <= tolerance and abs(int(left[1]) - int(right[1])) <= tolerance


def usd_preferred_select_product_blocker(
    dispatch: dict[str, Any],
    metadata: dict[str, Any],
    decision: dict[str, Any],
    relative_point: list[int] | None,
) -> str:
    if _page_type_value(metadata, default="") != "shop_page":
        return ""
    expected_price = _target_expected_price(dispatch)
    if expected_price is None:
        return ""
    words = _ocr_words_from_metadata(metadata)
    size = image_size(str(metadata.get("image_path") or ""))
    candidates = visual_shop_product_candidates_from_ocr_words(
        words,
        image_size_value=size,
        target_product_name=dispatch.get("target_product_name"),
    )
    if not candidates:
        products = metadata.get("products") if isinstance(metadata.get("products"), list) else []
        candidates = [dict(item) for item in products if isinstance(item, dict)]
    preferred = next(
        (
            candidate for candidate in candidates
            if labels_match(
                normalize_label(dispatch.get("target_product_name")),
                normalize_label(candidate.get("product_name") or candidate.get("name")),
            )
            and _prices_equal(candidate.get("price_text"), expected_price)
        ),
        None,
    )
    if not isinstance(preferred, dict):
        return ""
    preferred_point = candidate_relative_point(preferred)
    if not preferred_point:
        return ""
    if points_near(relative_point, preferred_point):
        return ""
    if _prices_equal(decision.get("price_text") or decision.get("price_usd"), _target_expected_price(dispatch)):
        return ""
    return "same-title USD product card is visible; select_product must target the USD-priced card"


def normalize_label(value: object) -> str:
    return " ".join(str(value or "").strip().lower().split())


def normalize_gold_amount_label(value: object) -> str | None:
    text = normalize_label(value)
    text = re.sub(r"(?<=\d)[,\s](?=\d)", "", text)
    match = re.search(r"(?<!\d)(\d{3,6})\s*金币(?!\w)", text)
    if not match:
        return None
    return f"{int(match.group(1))}金币"


def normalize_lucky_label(value: object) -> str:
    return "".join(str(value or "").translate(UNICODE_ROMAN_MAP).upper().split())


def lucky_variant_label(value: object) -> str | None:
    text = normalize_lucky_label(value)
    if "幸运" not in str(value or "") and "幸运" not in text:
        return None
    for rank in LUCKY_VARIANT_RANKS:
        if f"幸运{rank}级" in text:
            return f"幸运{rank}级"
    return None


def labels_match(expected: str, observed: str) -> bool:
    expected_variant = lucky_variant_label(expected)
    observed_variant = lucky_variant_label(observed)
    if expected_variant or observed_variant:
        return bool(expected_variant and observed_variant and expected_variant == observed_variant)
    expected_gold = normalize_gold_amount_label(expected)
    observed_gold = normalize_gold_amount_label(observed)
    if expected_gold or observed_gold:
        return bool(expected_gold and observed_gold and expected_gold == observed_gold)
    return bool(expected and observed and (expected == observed or expected in observed or observed in expected))


def validate_command_target(dispatch: dict[str, Any], command: dict[str, Any], decision: dict[str, Any], blockers: list[str]) -> None:
    dispatch_target = normalize_label(dispatch.get("target_product_name"))
    command_target = normalize_label(command.get("target_product_name") or decision.get("requested_product_name") or decision.get("product_name"))
    decision_product = normalize_label(decision.get("product_name"))
    decision_variant_raw = decision.get("variant_label")
    decision_variant = normalize_label(decision_variant_raw)
    if not command_target:
        blockers.append("command target_product_name missing for product/payment action")
    elif not labels_match(dispatch_target, command_target):
        blockers.append("command target_product_name does not match dispatch target_product_name")
    if decision_product and command_target and not labels_match(command_target, decision_product):
        blockers.append("agent decision product_name does not match command target_product_name")
    if decision_variant and command_target and not labels_match(command_target, decision_variant):
        blockers.append("agent decision variant_label does not match command target_product_name")
    if lucky_variant_label(command_target):
        evidence = [value for value in (decision_product, decision_variant) if value]
        if not any(labels_match(command_target, value) for value in evidence):
            blockers.append("exact lucky variant evidence missing from agent decision")


def validate_variant_command_target(dispatch: dict[str, Any], command: dict[str, Any], decision: dict[str, Any], blockers: list[str]) -> None:
    dispatch_target = normalize_label(dispatch.get("target_product_name"))
    command_target = normalize_label(command.get("target_product_name") or decision.get("requested_product_name") or decision.get("product_name"))
    if not command_target:
        blockers.append("command target_product_name missing for product/payment action")
        return
    if not labels_match(dispatch_target, command_target):
        blockers.append("command target_product_name does not match dispatch target_product_name")
        return

    target_quantity = target_variant_quantity(command_target) or target_variant_quantity(dispatch_target)
    if target_quantity is None:
        validate_command_target(dispatch, command, decision, blockers)
        return

    decision_variant_raw = str(decision.get("variant_label") or "")
    decision_quantity = _variant_quantity_from_text(decision_variant_raw) or target_variant_quantity(decision_variant_raw)
    if decision_quantity is None:
        blockers.append("agent decision variant_label quantity missing")
    elif decision_quantity != target_quantity:
        blockers.append("agent decision variant_label quantity does not match command target_product_name")


def agent_select_product_override_allowed(
    dispatch: dict[str, Any],
    command: dict[str, Any],
    metadata: dict[str, Any],
    decision: dict[str, Any],
    relative_point: list[int] | None,
) -> bool:
    if _page_type_value(metadata, default="") != "shop_page":
        return False
    if not relative_point:
        return False
    dispatch_target = normalize_label(dispatch.get("target_product_name"))
    command_target = normalize_label(command.get("target_product_name"))
    decision_product = normalize_label(decision.get("product_name"))
    decision_variant = normalize_label(decision.get("variant_label"))
    return bool(
        dispatch_target
        and (
            labels_match(dispatch_target, command_target)
            or labels_match(dispatch_target, decision_product)
            or labels_match(dispatch_target, decision_variant)
        )
    )


def plan_payload_for_agent_decision(action: str, metadata: dict[str, Any], decision: dict[str, Any]) -> dict[str, Any]:
    return {
        "ok": True,
        "page_type": _page_type_value(metadata),
        "next_command": action,
        "reason": str(decision.get("reason") or "agent visual decision authorized"),
        "candidates": [],
        "matched_candidate": None,
        "blockers": [],
        "payment_gate_policy": "agent_verified_dual_signal_required",
        "planned_at": datetime.now(timezone.utc).isoformat(),
    }


def final_authorization_skip_click_requested(dispatch: dict[str, Any], command: dict[str, Any]) -> bool:
    final_execution = dispatch.get("final_purchase_execution")
    if isinstance(final_execution, dict) and final_execution.get("skip_click_execution") is True:
        return True
    if dispatch.get("skip_click_execution") is True:
        return True
    decision = visual_decision(command)
    return command.get("skip_click_execution") is True or decision.get("skip_click_execution") is True


def dispatch_allows_live_final_execution(dispatch: dict[str, Any]) -> bool:
    payment_confirmation = dispatch.get("payment_confirmation") if isinstance(dispatch.get("payment_confirmation"), dict) else {}
    order_authorization = dispatch.get("order_authorization") if isinstance(dispatch.get("order_authorization"), dict) else {}
    final_execution = dispatch.get("final_purchase_execution") if isinstance(dispatch.get("final_purchase_execution"), dict) else {}
    return (
        payment_confirmation.get("confirmed") is True
        and order_authorization.get("authorized") is True
        and final_execution.get("authorized") is True
        and str(final_execution.get("mode") or "") == "live"
    )


def agent_payment_boundary_facts_verified(
    dispatch: dict[str, Any],
    metadata: dict[str, Any],
    decision: dict[str, Any],
    relative_point: list[int] | None,
) -> bool:
    if _page_type_value(metadata, default="") != "payment_page":
        return False
    if not relative_point:
        return False
    dispatch_target = normalize_label(dispatch.get("target_product_name"))
    decision_product = normalize_label(
        decision.get("product_name")
        or decision.get("matched_product_name")
        or decision.get("variant_label")
    )
    if not labels_match(dispatch_target, decision_product):
        return False
    return _prices_equal(
        decision.get("price_text") or decision.get("price_usd") or decision.get("matched_price_usd"),
        _target_expected_price(dispatch),
    )


def agent_payment_authorize_click_verified(
    dispatch: dict[str, Any],
    metadata: dict[str, Any],
    decision: dict[str, Any],
    relative_point: list[int] | None,
) -> bool:
    target_type = str(decision.get("target_type") or "").strip().lower()
    if target_type != "authorize_button":
        return False
    if dispatch_uses_qqma_main_control(dispatch):
        # QQMA has already verified the product, USD price and visible final
        # authorize control from the current payment-page grid.  The shared
        # coordinate_click schema intentionally carries only page, cell and
        # reason, so do not require obsolete product/price fields that the
        # public action cannot submit.  Keep execution fenced by the order's
        # durable live-authorization contract and the resolved same-frame point.
        return bool(
            _page_type_value(metadata, default="") == "payment_page"
            and relative_point
            and dispatch_allows_live_final_execution(dispatch)
        )
    return agent_payment_boundary_facts_verified(dispatch, metadata, decision, relative_point)


def dispatch_uses_qqma_main_control(dispatch: dict[str, Any]) -> bool:
    flow_mode = str(dispatch.get("recharge_flow_mode") or "").strip()
    task_type = str(dispatch.get("task_type") or "").strip()
    return flow_mode == "qqma_intervention_recharge_flow" or task_type == "arsenal_catalog_update_dispatch"


def action_guard_metadata(dispatch: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any]:
    normalized = _normalize_page_type_owner(dict(metadata))
    if dispatch_uses_qqma_main_control(dispatch):
        return qqma_owned_page_metadata(normalized)
    return infer_page_type(
        enrich_metadata_with_ocr(
            normalized,
            target_product_name=dispatch.get("target_product_name"),
        )
    )


def build_store_page_action(
    dispatch: dict[str, Any],
    command: dict[str, Any],
    metadata: dict[str, Any],
    *,
    execute: bool,
) -> StorePageAction:
    action = str(command.get("action") or "").strip()
    if action == "logout_account":
        metadata = normalize_metadata_paths(_normalize_page_type_owner(dict(metadata)))
    else:
        metadata = action_guard_metadata(dispatch, metadata)
    capabilities = metadata.get("capabilities") if isinstance(metadata.get("capabilities"), dict) else {}
    decision = visual_decision(command)
    current_page_type = _page_type_value(metadata)
    blockers: list[str] = []
    relative_point = None
    wheel_delta = None
    scroll_method = None
    selected_column = None
    requires_post_action_screenshot = True
    skip_click_execution = False
    payload: dict[str, Any]

    if action == "coordinate_click":
        if str(decision.get("target_type") or "").strip().lower() == "close_button":
            decision["target_type"] = "page_exit"
        decision_screen_matches(decision, metadata, blockers)
        current_page_type = _page_type_value(metadata)
        backend_payment_exit = current_page_type == "payment_page" and payment_page_backend_page_exit(command, decision)
        # Main-control and Arsenal clicks always use the model's current grid.
        # Backend exit intent permits leaving checkout, but never owns its point.
        # The snap is retained only for the separate legacy autonomous planner.
        legacy_payment_exit_snap = backend_payment_exit and not dispatch_uses_qqma_main_control(dispatch)
        if legacy_payment_exit_snap:
            relative_point, snap_source = payment_page_exit_snap(metadata)
        else:
            relative_point = decision_relative_point(decision, metadata)
            snap_source = "agent_decision_relative_point"
        if not relative_point:
            blockers.append("runner-owned payment page exit point missing" if legacy_payment_exit_snap else "agent decision relative_point missing")
        payload = plan_payload_for_agent_decision(action, metadata, decision)
        if legacy_payment_exit_snap:
            payload["payment_page_exit_snap"] = {
                "owner": "steam_wotb_store_page_runner",
                "source": snap_source,
                "reason": "backend-bound page_exit ignores QQMA grid/relative point and uses the canonical Steam safety control",
            }
        if current_page_type == "payment_page" and not backend_payment_exit:
            if not agent_payment_authorize_click_verified(dispatch, metadata, decision, relative_point):
                blockers.append("payment_page coordinate_click requires QQMA visual verification of target product, USD price, and final authorize button")
            else:
                payload["authorization_channel"] = "qqma_visual_authorization_click"
                payload["authorization_button_verified"] = True
                payload["authorization_owner"] = "qqma_native_visual"
                if final_authorization_skip_click_requested(dispatch, command):
                    skip_click_execution = True
                    payload["skip_click_execution"] = True
                    payload["authorization_result"] = "skip_click_completed"
                    payload["authorization_skip_reason"] = "validation/skip-click policy forbids executing the final Steam authorize click"
        payload["current_page_coordinate_click"] = {
            "owner": "steam_wotb_store_page_runner" if legacy_payment_exit_snap else "runner_store_page_executor",
            "source": snap_source,
            "reason": "legacy autonomous payment exit uses its planner point; model-controlled clicks preserve the current-frame model point",
        }
    elif action == "select_product":
        decision = normalize_select_product_decision(decision)
        decision_screen_matches(decision, metadata, blockers, require_page_type=True)
        current_page_type = _page_type_value(metadata)
        validate_command_target(dispatch, command, decision, blockers)
        relative_point = decision_relative_point(decision, metadata)
        if not relative_point:
            blockers.append("agent decision relative_point missing")
        usd_priority_blocker = usd_preferred_select_product_blocker(dispatch, metadata, decision, relative_point)
        if usd_priority_blocker:
            blockers.append(usd_priority_blocker)
        if not agent_select_product_override_allowed(dispatch, command, metadata, decision, relative_point):
            blockers.append("QQMA image decision did not match the target product")
        payload = plan_payload_for_agent_decision(action, metadata, decision)
        payload["qqma_image_selection"] = {
            "owner": "QQMA image recognition",
            "reason": "QQMA selected the visible shop/push product from the current screenshot; runner only executes the supplied point",
            "product_name": str(decision.get("product_name") or ""),
            "variant_label": str(decision.get("variant_label") or ""),
            "price_text": str(decision.get("price_text") or decision.get("price_usd") or ""),
            "requires_later_price_verification": True,
        }
        requires_post_action_screenshot = False
    elif action == "select_product_variant":
        decision_screen_matches(decision, metadata, blockers, require_page_type=True)
        current_page_type = _page_type_value(metadata)
        validate_variant_command_target(dispatch, command, decision, blockers)
        relative_point = decision_relative_point(decision, metadata)
        if not relative_point:
            blockers.append("agent decision relative_point missing")
        if not str(decision.get("variant_label") or "").strip():
            blockers.append("agent decision variant_label missing")
        if not _prices_equal(decision.get("price_text"), _target_expected_price(dispatch)):
            blockers.append("agent decision price_text does not match expected/max USD price")
        payload = plan_payload_for_agent_decision(action, metadata, decision)
        payload["post_variant_payment_reveal"] = {
            "wheel_delta": PAYMENT_AUTHORIZE_REVEAL_WHEEL_DELTA,
            "delay_seconds": POST_BUY_PAYMENT_REVEAL_DELAY_SECONDS,
            "execution_owner": "runner_same_operation",
            "reason": "some product-detail variant price controls open Steam checkout directly; runner reveals authorization if checkout appears",
        }
    elif action == "switch_purchase_page":
        decision_screen_matches(decision, metadata, blockers, require_page_type=True)
        current_page_type = _page_type_value(metadata)
        validate_command_target(dispatch, command, decision, blockers)
        direction = str(decision.get("direction") or "next").strip().lower()
        if direction not in DETAIL_PURCHASE_PAGE_SWITCH_DIRECTIONS:
            blockers.append("agent decision direction must be next or previous")
        if current_page_type != "product_detail_page":
            blockers.append("switch_purchase_page requires product_detail_page")
        relative_point = decision_relative_point(decision, metadata) or detail_purchase_page_switch_point(str(metadata.get("image_path") or ""), direction)
        if not relative_point:
            blockers.append("purchase page switch control not visible")
        payload = plan_payload_for_agent_decision(action, metadata, decision)
        payload["purchase_page_switch"] = {
            "direction": direction,
            "target_product_name": str(dispatch.get("target_product_name") or ""),
        }
        payload["post_switch_payment_reveal"] = {
            "wheel_delta": PAYMENT_AUTHORIZE_REVEAL_WHEEL_DELTA,
            "delay_seconds": POST_BUY_PAYMENT_REVEAL_DELAY_SECONDS,
            "execution_owner": "runner_same_operation",
            "reason": "some detail-page purchase-mode switches open Steam checkout directly; runner reveals authorization if checkout appears",
        }
    elif action == "scroll_store":
        decision_screen_matches(decision, metadata, blockers)
        current_page_type = _page_type_value(metadata)
        relative_point = decision_relative_point(decision, metadata) or candidate_relative_point({"relative_center": decision.get("scroll_origin")})
        if not relative_point and decision.get('grid_cell'):
            blockers.append('scroll_store grid_cell is absent from the current grid')
        elif not relative_point:
            size = image_size(str(metadata.get("image_path") or ""))
            relative_point = [round(size[0] * 0.55), round(size[1] * 0.55)] if size else None
        wheel_delta = normalized_scroll_delta(decision, metadata)
        if wheel_delta is None:
            blockers.append("agent decision wheel_delta missing")
        if current_page_type == "payment_page":
            if abs(int(wheel_delta)) > PAYMENT_VIEW_ADJUST_MAX_WHEEL_DELTA:
                blockers.append(
                    f"payment page scroll wheel_delta exceeds bounded reveal follow-up limit {PAYMENT_VIEW_ADJUST_MAX_WHEEL_DELTA}"
                )
        scroll_method = "mouse_wheel"
        payload = plan_payload_for_agent_decision(action, metadata, decision)
        if current_page_type == "payment_page":
            payload["pre_scroll_click"] = "canonical_payment_page_scroll_origin_single_left_click"
            payload["window_activation"] = "shared_with_post_checkout_reveal"
            payload["cursor_recenter_policy"] = "move pointer to canonical payment-page scroll origin before follow-up scroll"
    elif action == "return_to_shop":
        current_page_type = _page_type_value(metadata)
        close_point = visible_top_left_close_x_point(metadata)
        task_popup_with_close_x = current_page_type == "task_popup" and close_point is not None
        decision_screen_matches(decision, metadata, blockers, require_page_type=not task_popup_with_close_x)
        if (
            current_page_type != "product_detail_page"
            and not metadata_rejected_visual_detail_without_usd(metadata)
            and not task_popup_with_close_x
        ):
            blockers.append("return_to_shop requires product_detail_page")
        relative_point = decision_relative_point(decision, metadata)
        if task_popup_with_close_x:
            relative_point = close_point
        if not relative_point:
            relative_point = product_detail_back_point(image_size(str(metadata.get("image_path") or "")))
        if not relative_point:
            blockers.append("agent decision relative_point missing")
        payload = plan_payload_for_agent_decision(action, metadata, decision)
        if task_popup_with_close_x:
            payload["return_to_shop_dynamic_exit_snap"] = {
                "owner": "runner_top_left_close_x_detector",
                "reason": "catalog product details can be classified as task_popup; return_to_shop closes the detected visible top-left dynamic exit control",
            }
        if metadata_rejected_visual_detail_without_usd(metadata):
            payload["non_usd_detail_recovery"] = {
                "reason": "visual product detail frame has no USD price marker; return to shop and try another same-title/USD candidate",
                "metadata_blockers": list(metadata.get("blockers") or []),
            }
        requires_post_action_screenshot = True
    elif action == "reveal_payment_authorize":
        blockers.append("standalone reveal_payment_authorize is removed; rely on the runner-owned post-buy 3s + -480 reveal and then QQMA-native visual verification on the returned Steam screenshot")
        payload = plan_payload_for_agent_decision(action, metadata, decision)
    elif action == "logout_account":
        points = logout_sequence_points(decision, metadata)
        relative_point = points.get("settings_gear")
        required_points = ("left_rail_scroll_start", "left_rail_scroll_end", "settings_gear", "disconnect_button")
        missing = [name for name in required_points if not points.get(name)]
        if missing:
            blockers.append(f"logout sequence points missing: {', '.join(missing)}")
        payload = plan_payload_for_agent_decision(action, metadata, decision)
        payload["logout_stage"] = "game_logout_rail_script"
        payload["logout_input_method"] = "mouse_drag_then_click"
        payload["logout_sequence"] = points
        requires_post_action_screenshot = True
    else:
        blockers.append(f"unsupported store page action: {action}")
        payload = plan_payload_for_agent_decision(action or "unsupported", metadata, decision)

    point = execution_absolute_point(metadata, relative_point)
    if relative_point and not point:
        blockers.append("window_rect missing for absolute point")
    executed = False
    if execute and not blockers and not skip_click_execution:
        try:
            hwnd = focus_window(str(metadata.get("window_title") or "Blitz"))
            time.sleep(0.2)
            if action == "logout_account":
                payload["logout_runtime"] = execute_game_logout_rail_sequence(metadata, {}, hwnd=hwnd)
            elif action == "scroll_store":
                assert wheel_delta is not None
                exec_point = execution_absolute_point(metadata, relative_point, hwnd=hwnd)
                assert exec_point is not None
                if current_page_type == "payment_page":
                    click_point_repeated(exec_point, 1, hwnd=hwnd)
                scroll_window(exec_point, wheel_delta, hwnd=hwnd)
            else:
                exec_point = execution_absolute_point(metadata, relative_point, hwnd=hwnd)
                assert exec_point is not None
                if action == "switch_purchase_page":
                    click_point_with_hover_delay(exec_point, DETAIL_PURCHASE_PAGE_SWITCH_HOVER_DELAY_SECONDS, hwnd=hwnd)
                else:
                    click_point_repeated(exec_point, 1, hwnd=hwnd)
                if action == "coordinate_click" and coordinate_click_triggers_post_buy_payment_reveal(metadata, decision):
                    perform_same_operation_post_checkout_reveal(payload, metadata, relative_point, hwnd, payload_key="post_buy_payment_reveal")
                elif action == "select_product_variant":
                    perform_same_operation_post_checkout_reveal(payload, metadata, relative_point, hwnd, payload_key="post_variant_payment_reveal")
                elif action == "switch_purchase_page":
                    perform_post_checkout_reveal(payload, metadata, relative_point, hwnd, payload_key="post_switch_payment_reveal")
            executed = True
        except Exception as exc:
            # Both host and CLI callers must receive a failed action receipt.
            # A multi-input action may have partially executed: never replay it
            # here, or describe the exception as proof that no input occurred.
            api = str(getattr(exc, "funcname", "") or "")
            payload["execution_error"] = {
                "type": type(exc).__name__,
                "api": api,
                "winerror": getattr(exc, "winerror", None),
                "completion": "unconfirmed_may_be_partial",
                "automatic_replay": False,
            }
            reason = f"desktop input execution failed ({api or type(exc).__name__}); completion unconfirmed, inspect a fresh frame before any retry"
            if api == "SetCursorPos":
                reason += "; Windows rejected cursor positioning: check interactive desktop availability, not another grid cell"
            blockers.append(reason)

    return StorePageAction(
        ok=not blockers,
        action=action,
        page_type=_page_type_value(metadata, default=_page_type_value(payload)),
        flow_state=payload,
        metadata_path=str(metadata.get("metadata_path") or "") or None,
        screenshot_path=str(metadata.get("image_path") or "") or None,
        selected_column=selected_column,
        relative_point=relative_point,
        absolute_point=point,
        wheel_delta=wheel_delta,
        scroll_method=scroll_method,
        requires_post_action_screenshot=requires_post_action_screenshot,
        executed=executed,
        blockers=blockers,
        marker_report={"skip_click_execution": True} if skip_click_execution and not blockers else None,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Observe WOTB store page and execute a guarded store command.")
    parser.add_argument("--dispatch", required=True)
    parser.add_argument("--command", required=True)
    parser.add_argument("--metadata", help="Existing observation metadata JSON. If omitted, capture the current Blitz window.")
    parser.add_argument("--output", required=True)
    parser.add_argument("--capture-dir", default="artifacts/steam_wotb_store_scans")
    parser.add_argument("--execute", action="store_true")
    return parser.parse_args()


def main() -> int:
    configure_utf8_stdio()
    enable_dpi_awareness()
    args = parse_args()
    metadata = load_json(Path(args.metadata)) if args.metadata else capture_current_page(Path(args.capture_dir))
    report = build_store_page_action(
        load_json(Path(args.dispatch)),
        load_json(Path(args.command)),
        metadata,
        execute=args.execute,
    )
    payload = asdict(report)
    write_json(Path(args.output), payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if report.ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
