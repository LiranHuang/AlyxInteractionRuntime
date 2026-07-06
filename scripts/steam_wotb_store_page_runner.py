#!/usr/bin/env python3
"""Observe and act on WOTB store pages for QQMA runner commands.

This is the in-game-page executor for the recharge runner. It observes the
current WOTB page and executes only an agent-approved visual decision for that
exact screenshot. It never advances through shop navigation from remembered
state alone.
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import platform
import re
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from steam_wotb_window_placement import ensure_window_on_target_monitor
except ModuleNotFoundError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from steam_wotb_window_placement import ensure_window_on_target_monitor


ROOT = Path(__file__).resolve().parents[1]
PLANNER_PATH = ROOT / "scripts/steam_wotb_purchase_planner.py"
CAPTURE_PATH = ROOT / "scripts/steam_wotb_capture_sample.py"
SAFE_ACTION_PATH = ROOT / "scripts/steam_wotb_safe_action_plan.py"
RECOGNIZER_PATH = ROOT / "scripts/steam_wotb_screen_recognizer.py"
DEFAULT_SCROLL_WHEEL_DELTA = 2400
PAYMENT_SCROLL_BLOCKER = "payment page scrolling is disabled; stop for Steam authorization hard-stop verification"
PAYMENT_AUTHORIZE_REVEAL_WHEEL_DELTA = -360
PAYMENT_VIEW_ADJUST_MAX_WHEEL_DELTA = 480
VIEW_ADJUST_MAX_WHEEL_DELTA = 2400
STEAM_CHECKOUT_BACK_POINT_RATIO = (0.155, 0.220)
STEAM_CANCEL_TRANSACTION_BUTTON_RATIO = (0.437, 0.577)
STEAM_CHECKOUT_ESCAPE_ANCHOR_RATIO = (0.500, 0.500)
STEAM_POST_CANCEL_EXIT_TIMEOUT_SECONDS = 4.0
STEAM_POST_CANCEL_EXIT_POLL_SECONDS = 0.5
STEAM_POST_CANCEL_LOGOUT_DELAY_SECONDS = 5.0
POST_BUY_PAYMENT_REVEAL_DELAY_SECONDS = 2.0
POST_BUY_PAYMENT_REVEAL_POINT_RATIO = (0.50, 0.50)
POST_STEAM_CLOSE_MIN_BACK_CLICKS = 2
STEAM_CANCEL_DIALOG_APPEAR_DELAY_SECONDS = 0.85
GAME_LOGOUT_GARAGE_WAIT_MAX_BACK_CLICKS = 4
GAME_LOGOUT_BACK_CAPTURE_DELAY_SECONDS = 0.75
GAME_LOGOUT_LEFT_RAIL_SCROLL_DELTA = -3600
GAME_LOGOUT_LEFT_RAIL_SCROLL_REPEATS = 2
GAME_LOGOUT_LEFT_RAIL_SCROLL_DELAY_SECONDS = 0.20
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
    ("premium", "高级账号"),
    ("container", "集装箱"),
)
SHOP_CATEGORY_Y_FRACTIONS = (0.233, 0.313, 0.406, 0.489, 0.587, 0.679, 0.770, 0.858)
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
    "premium": "premium",
    "premium_account": "premium",
    "高级账号": "premium",
    "container": "container",
    "containers": "container",
    "集装箱": "container",
}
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


@dataclass
class StorePageAction:
    ok: bool
    action: str
    screen_id: str
    purchase_plan: dict[str, Any]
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


def load_json(path: Path) -> dict[str, Any]:
    return normalize_metadata_paths(json.loads(path.read_text(encoding="utf-8")))


def grid_cell_relative_point(grid_json: object, cell_id: object) -> list[int] | None:
    grid_path = local_artifact_path(str(grid_json or "")) or Path(str(grid_json or "").strip())
    target_cell = str(cell_id or "").strip().upper()
    if not target_cell or not grid_path.exists():
        return None
    try:
        grid = load_json(grid_path)
    except Exception:
        return None
    for cell in grid.get("cells") or []:
        if not isinstance(cell, dict):
            continue
        if str(cell.get("id") or "").strip().upper() != target_cell:
            continue
        center = cell.get("center")
        if isinstance(center, list) and len(center) == 2:
            return [int(center[0]), int(center[1])]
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
    return Path(raw)


def normalize_metadata_paths(metadata: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(metadata)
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


def has_green_cart_anchor(image_path: str | None) -> bool:
    if not image_path:
        return False
    metadata = {"image_path": image_path}
    if top_right_shop_cart_entry_point(metadata):
        return True
    return False


def top_right_shop_cart_entry_point(metadata: dict[str, Any]) -> list[int] | None:
    image_path = str(metadata.get("image_path") or "")
    if not image_path:
        return None
    try:
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
        width, height = image.size
        left = round(width * 0.92)
        right = round(width * 0.99)
        top = 0
        bottom = round(height * 0.12)
        crop = image.crop((left, top, right, bottom))
        red_badge_pixels: list[tuple[int, int]] = []
        for y in range(crop.height):
            for x in range(crop.width):
                red, green_value, blue = crop.getpixel((x, y))
                if red > 180 and green_value < 95 and blue < 95:
                    red_badge_pixels.append((left + x, top + y))
        if len(red_badge_pixels) < 150:
            return None
        avg_x = round(sum(x for x, _ in red_badge_pixels) / len(red_badge_pixels))
        avg_y = round(sum(y for _, y in red_badge_pixels) / len(red_badge_pixels))
        return [max(left, avg_x - round(width * 0.02)), min(bottom, avg_y + round(height * 0.012))]
    except Exception:
        return None


def top_right_shop_cart_entry_region(metadata: dict[str, Any], point: list[int] | None) -> bool:
    if not point:
        return False
    size = image_size(str(metadata.get("image_path") or ""))
    if not size:
        return False
    width, height = size
    return int(point[0]) >= round(width * 0.92) and int(point[1]) <= round(height * 0.12)


def normalize_lobby_shop_entry_point(action: str, metadata: dict[str, Any], relative_point: list[int] | None) -> list[int] | None:
    if action not in {"continue_to_shop", "open_shop", "open_shop_category"}:
        return relative_point
    if str(metadata.get("screen_id") or "") not in {"lobby_page", "profile_page"}:
        return relative_point
    if top_right_shop_cart_entry_region(metadata, relative_point):
        return relative_point
    return top_right_shop_cart_entry_point(metadata) or relative_point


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
    try:
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
        width, height = image.size
        header = image.crop((0, 0, width, round(height * 0.12)))
        tab_band = image.crop((round(width * 0.18), round(height * 0.10), width, round(height * 0.22)))
        dark_header = 0
        gray_tabs = 0
        for red, green, blue in header.getdata():
            if red < 55 and green < 65 and blue < 75:
                dark_header += 1
        for red, green, blue in tab_band.getdata():
            if 45 <= red <= 115 and 45 <= green <= 125 and 45 <= blue <= 135 and abs(red - green) < 35:
                gray_tabs += 1
        if dark_header > header.width * header.height * 0.45 and gray_tabs > tab_band.width * tab_band.height * 0.25:
            return True
        return dark_header > header.width * header.height * 0.35 and has_left_category_rail(image_path)
    except Exception:
        return False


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
        return (
            panel_dark > panel_area * 0.55
            and bottom_dark > bottom_area * 0.45
            and bottom_green > bottom_area * 0.05
            and bottom_bright > bottom_area * 0.08
        )
    except Exception:
        return False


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
    if direction == "previous":
        return [round(width * 0.165), round(height * 0.892)]
    return [round(width * 0.457), round(height * 0.892)]


def normalize_shop_category(value: object) -> str:
    text = str(value or "").strip()
    return SHOP_CATEGORY_ALIASES.get(text, SHOP_CATEGORY_ALIASES.get(text.lower(), text))


def category_slot_index(category: object) -> int | None:
    normalized = normalize_shop_category(category)
    for index, (key, label) in enumerate(SHOP_CATEGORY_SLOTS):
        if normalized in {key, label}:
            return index
    return None


def category_point_from_metadata(metadata: dict[str, Any], category: object) -> dict[str, Any]:
    index = category_slot_index(category)
    if index is None:
        return {"ok": False, "reason": "unknown_category", "category": str(category or "")}
    image_path = str(metadata.get("image_path") or "")
    size = image_size(image_path)
    if not size:
        return {"ok": False, "reason": "image_size_unavailable", "category": str(category or "")}
    if not looks_like_store_frame(image_path):
        return {"ok": False, "reason": "store_frame_not_visible", "category": str(category or "")}
    width, height = size
    key, label = SHOP_CATEGORY_SLOTS[index]
    point = [round(width * 0.055), round(height * SHOP_CATEGORY_Y_FRACTIONS[index])]
    return {
        "ok": True,
        "category": key,
        "label": label,
        "relative_point": point,
        "screen_id": "shop_page",
        "reason": f"weak visual category rail slot {index + 1}: {label}",
        "confidence": 0.62,
    }


def default_store_scroll_decision(metadata: dict[str, Any], *, wheel_delta: int = -DEFAULT_SCROLL_WHEEL_DELTA) -> dict[str, Any]:
    size = image_size(str(metadata.get("image_path") or ""))
    if size:
        width, height = size
        point = [round(width * 0.56), round(height * 0.58)]
    else:
        point = [900, 700]
    return {
        "screen_id": str(metadata.get("screen_id") or "shop_page"),
        "relative_point": point,
        "wheel_delta": int(wheel_delta),
        "reason": "autonomous weak-vision store scan: target not safely matched on current viewport, scroll product list",
    }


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


def _ocr_words_with_pytesseract(image_path: str) -> list[dict[str, Any]]:
    import pytesseract
    from PIL import Image

    data = pytesseract.image_to_data(Image.open(image_path), lang="chi_sim+eng", output_type=pytesseract.Output.DICT)
    words: list[dict[str, Any]] = []
    for index, text in enumerate(data.get("text") or []):
        token = str(text or "").strip()
        if not token:
            continue
        try:
            confidence = float(data["conf"][index])
        except Exception:
            confidence = -1.0
        words.append({
            "text": token,
            "left": int(data["left"][index]),
            "top": int(data["top"][index]),
            "width": int(data["width"][index]),
            "height": int(data["height"][index]),
            "confidence": confidence,
        })
    return words


def _ocr_words_with_tesseract_cli(image_path: str) -> list[dict[str, Any]]:
    if not shutil.which("tesseract"):
        return []
    result = subprocess.run(
        ["tesseract", image_path, "stdout", "-l", "chi_sim+eng", "tsv"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=8,
        check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return []
    reader = csv.DictReader(result.stdout.splitlines(), delimiter="\t")
    words: list[dict[str, Any]] = []
    for row in reader:
        token = str(row.get("text") or "").strip()
        if not token:
            continue
        try:
            confidence = float(row.get("conf") or -1)
        except ValueError:
            confidence = -1.0
        try:
            words.append({
                "text": token,
                "left": int(float(row.get("left") or 0)),
                "top": int(float(row.get("top") or 0)),
                "width": int(float(row.get("width") or 0)),
                "height": int(float(row.get("height") or 0)),
                "confidence": confidence,
            })
        except ValueError:
            continue
    return words


def ocr_words_from_image(image_path: str | None) -> list[dict[str, Any]]:
    if not image_path:
        return []
    try:
        return _ocr_words_with_pytesseract(image_path)
    except Exception:
        return _ocr_words_with_tesseract_cli(image_path)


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


def _price_from_word(word: dict[str, Any]) -> str | None:
    text = str(word.get("text") or "").strip()
    match = PRICE_TOKEN_RE.search(text)
    if not match:
        return None
    return f"${match.group(1) or match.group(2)}"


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
            if dy > max(38.0, height * 0.055) or dx > max(260.0, width * 0.24):
                continue
            score = dy * 2.0 + dx * 0.25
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
    candidates = visual_detail_variant_candidates_from_ocr_words(words, image_size_value=image_size(str(metadata.get("image_path") or "")))
    for candidate in candidates:
        if int(candidate.get("quantity") or 0) != target_quantity:
            continue
        if not _prices_equal(candidate.get("price_text"), expected_price):
            continue
        enriched = dict(candidate)
        enriched["product_name"] = str(dispatch.get("target_product_name") or "")
        return enriched
    size = image_size(str(metadata.get("image_path") or ""))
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
    target_quantity = target_variant_quantity(dispatch.get("target_product_name"))
    if target_quantity is not None:
        variant = visual_target_detail_variant_candidate(dispatch, metadata)
        if not variant:
            return None
    return {
        "product_name": str(dispatch.get("target_product_name") or ""),
        "variant_label": str(dispatch.get("target_product_name") or ""),
        "price_text": f"${expected_price:.2f}",
        "relative_center": buy_point,
        "source": "visual_ocr_detail_buy_price_green_button",
    }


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
        "screen_id": str(metadata.get("screen_id") or "product_detail_page"),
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


def enrich_metadata_with_ocr(metadata: dict[str, Any]) -> dict[str, Any]:
    metadata = normalize_metadata_paths(metadata)
    if metadata.get("products") or metadata.get("ocr_text"):
        return metadata
    image_path = str(metadata.get("image_path") or "")
    if not image_path:
        return metadata
    words = ocr_words_from_image(image_path)
    try:
        metadata["ocr_words"] = words
        metadata["ocr_text"] = " ".join(str(word.get("text") or "") for word in words).strip()
    except Exception as exc:
        metadata.setdefault("blockers", []).append(f"OCR unavailable: {exc}")
    products = visual_gold_product_candidates_from_ocr_words(words, image_size_value=image_size(image_path), image_path=image_path)
    if products:
        metadata["products"] = products
        metadata["visual_product_anchor_method"] = "ocr_gold_amount_usd_column"
    variants = visual_detail_variant_candidates_from_ocr_words(words, image_size_value=image_size(image_path))
    if variants:
        metadata["product_variants"] = variants
    return metadata


def infer_screen_id(metadata: dict[str, Any]) -> dict[str, Any]:
    metadata = normalize_metadata_paths(metadata)
    if str(metadata.get("screen_id") or "unknown") != "unknown":
        return metadata
    image_path = str(metadata.get("image_path") or "")
    text = " ".join(str(metadata.get(key) or "") for key in ("ocr_text", "note", "product_name", "price_text"))
    if text.strip():
        recognizer = load_module(RECOGNIZER_PATH, "steam_wotb_screen_recognizer_for_store_page_runner")
        screen_id, confidence, anchors = recognizer.classify_text(text)
        if screen_id == "loading_page" and confidence >= 0.5:
            metadata["screen_id"] = "loading_page"
            metadata["screen_inference"] = {"method": "ocr_keywords", "confidence": confidence, "anchors": anchors}
            return metadata
    if looks_like_profile_frame(image_path):
        metadata["screen_id"] = "profile_page"
        metadata["screen_inference"] = {"method": "visual_profile_frame", "confidence": 0.62, "anchors": ["profile_header", "profile_stats"]}
        return metadata
    if looks_like_steam_checkout_frame(image_path):
        metadata["screen_id"] = "payment_page"
        metadata["screen_inference"] = {"method": "visual_steam_checkout_frame", "confidence": 0.65, "anchors": ["steam_browser_toolbar", "steam_blue_checkout_panel"]}
        return metadata
    if looks_like_loading_frame(image_path):
        metadata["screen_id"] = "loading_page"
        metadata["screen_inference"] = {"method": "visual_loading_frame", "confidence": 0.64, "anchors": ["center_loading_text", "sync_emblem", "no_action_controls"]}
        return metadata
    if training_room_visible(image_path):
        metadata["screen_id"] = "training_room_page"
        metadata["screen_inference"] = {"method": "visual_training_room", "confidence": 0.75, "anchors": ["training_room_green_button", "team_columns"]}
        return metadata
    if looks_like_product_detail_frame(image_path):
        metadata["screen_id"] = "product_detail_page"
        metadata["screen_inference"] = {"method": "visual_product_detail_frame", "confidence": 0.68, "anchors": ["green_buy_button", "dark_product_panel"]}
        return metadata
    if looks_like_store_frame(image_path) and not has_green_cart_anchor(image_path):
        metadata["screen_id"] = "shop_page"
        metadata["screen_inference"] = {"method": "visual_store_frame", "confidence": 0.55, "anchors": ["dark_header", "store_tabs"]}
        return metadata
    if looks_like_login_frame(image_path):
        metadata["screen_id"] = "login_page"
        metadata["screen_inference"] = {"method": "visual_login_frame", "confidence": 0.7, "anchors": ["credential_fields", "green_login_button", "server_status"]}
        return metadata
    if steam_cancel_transaction_dialog_visible(metadata):
        metadata["screen_id"] = "payment_page"
        metadata["screen_inference"] = {"method": "ocr_steam_cancel_transaction_dialog", "confidence": 0.75, "anchors": ["cancel_transaction", "continue_transaction"]}
        return metadata
    if text.strip():
        recognizer = load_module(RECOGNIZER_PATH, "steam_wotb_screen_recognizer_for_store_page_runner")
        screen_id, confidence, anchors = recognizer.classify_text(text)
        if screen_id != "unknown" and confidence >= 0.5:
            metadata["screen_id"] = screen_id
            metadata["screen_inference"] = {"method": "ocr_keywords", "confidence": confidence, "anchors": anchors}
            return metadata
    if looks_like_lobby_frame(image_path):
        metadata["screen_id"] = "lobby_page"
        metadata["screen_inference"] = {"method": "visual_lobby_frame", "confidence": 0.68, "anchors": ["orange_battle_button", "left_feature_rail", "bottom_tank_carousel"]}
        return metadata
    # Conservative visual fallback for captured in-game garage/lobby: a Blitz
    # window with no store/payment/product anchors should only be allowed to
    # open the non-payment shop cart, never to select a product.
    if metadata.get("image_path") and metadata.get("window_rect"):
        metadata["screen_id"] = "lobby_page"
        metadata["screen_inference"] = {"method": "window_capture_fallback", "confidence": 0.35, "anchors": ["blitz_window"]}
    return metadata


def capture_current_page(output_dir: Path) -> dict[str, Any]:
    command = [
        sys.executable,
        str(CAPTURE_PATH),
        "--screen-id",
        "unknown",
        "--output-dir",
        str(output_dir),
        "--window-title-keyword",
        "Blitz",
        "--note",
        "qqma_runner_store_page_observation",
    ]
    result = subprocess.run(
        command,
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "capture failed")[-500:])
    return json.loads(result.stdout)


def absolute_point(metadata: dict[str, Any], relative_point: list[int] | None) -> list[int] | None:
    if not relative_point:
        return None
    rect = metadata.get("window_rect")
    if isinstance(rect, list) and len(rect) >= 2:
        return [int(rect[0]) + int(relative_point[0]), int(rect[1]) + int(relative_point[1])]
    return None


def execution_absolute_point(metadata: dict[str, Any], relative_point: list[int] | None, hwnd: int | None = None) -> list[int] | None:
    point = absolute_point(metadata, relative_point)
    if not relative_point:
        return point
    size = image_size(str(metadata.get("image_path") or ""))
    if not size:
        return point
    rect = metadata.get("window_rect")
    if isinstance(rect, list) and len(rect) >= 4:
        try:
            window_left = int(rect[0])
            window_top = int(rect[1])
            window_width = int(rect[2])
            window_height = int(rect[3])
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
    win32api.SetCursorPos(screen_point)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    if hwnd:
        client_x, client_y = win32gui.ScreenToClient(hwnd, screen_point)
        lparam = (client_y << 16) | (client_x & 0xFFFF)
        win32gui.PostMessage(hwnd, win32con.WM_MOUSEMOVE, 0, lparam)
        win32gui.PostMessage(hwnd, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, lparam)
        win32gui.PostMessage(hwnd, win32con.WM_LBUTTONUP, 0, lparam)


def click_point_repeated(point: list[int], count: int, hwnd: int | None = None) -> None:
    for index in range(max(1, int(count))):
        click_point(point, hwnd=hwnd)
        if index + 1 < count:
            time.sleep(0.25)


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


def scroll_window(point: list[int], wheel_delta: int, hwnd: int | None = None) -> None:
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
    win32api.SetCursorPos((int(point[0]), int(point[1])))
    win32api.mouse_event(win32con.MOUSEEVENTF_WHEEL, 0, 0, int(wheel_delta), 0)


def default_logout_point(name: str, size: tuple[int, int] | None) -> list[int] | None:
    if not size:
        return None
    width, height = size
    defaults = {
        "garage_back_arrow": [round(min(width * 0.046, 76)), round(min(height * 0.085, 121))],
        "left_rail_scroll_start": [round(width * 0.049), round(height * 0.820)],
        "left_rail_scroll_end": [round(width * 0.049), round(height * 0.550)],
        "settings_gear": [round(width * 0.050), round(height * 0.923)],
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
    for y in range(y0, y1, 3):
        for x in range(x0, x1, 3):
            r, g, b = image.getpixel((x, y))
            if g > 80 and g > r + 20 and g > b + 20:
                green_pixels += 1
    return green_pixels >= 700


def logout_return_back_clicks(screen_id: str, metadata: dict[str, Any] | None = None) -> int:
    if screen_id == "payment_page":
        return 0
    if screen_id == "lobby_page":
        return 0
    if screen_id == "profile_page":
        return 1
    if screen_id == "training_room_page":
        return 1
    if screen_id in {"product_detail_page", "product_page"}:
        return 2
    if screen_id == "shop_page":
        return 1
    if metadata and garage_home_visible(metadata):
        return 0
    return 1


def logout_uncertain_screen_min_back_clicks(metadata: dict[str, Any] | None = None) -> int:
    if not metadata or garage_home_visible(metadata):
        return 0
    inference = metadata.get("screen_inference") if isinstance(metadata.get("screen_inference"), dict) else {}
    if str(inference.get("method") or "") == "window_capture_fallback":
        return POST_STEAM_CLOSE_MIN_BACK_CLICKS
    return 0


def planned_logout_return_back_clicks(
    screen_id: str,
    metadata: dict[str, Any] | None = None,
    *,
    force_initial_back: bool = False,
    min_back_clicks: int = 0,
) -> int:
    back_clicks = logout_return_back_clicks(screen_id, metadata)
    if force_initial_back:
        back_clicks = max(back_clicks, 1)
    if min_back_clicks:
        back_clicks = max(back_clicks, int(min_back_clicks))
    return back_clicks


def logout_screen_id(decision: dict[str, Any], metadata: dict[str, Any]) -> str:
    decision_screen_id = str(decision.get("screen_id") or "").strip()
    metadata_screen_id = str(metadata.get("screen_id") or "unknown").strip()
    if decision_screen_id == "payment_page":
        return "payment_page"
    if decision_screen_id in {"profile_page", "lobby_page", "shop_page", "product_page", "product_detail_page", "training_room_page"}:
        return decision_screen_id
    if steam_cancel_transaction_dialog_visible(metadata):
        return "payment_page"
    return metadata_screen_id


def steam_checkout_back_point(size: tuple[int, int] | None) -> list[int] | None:
    if not size:
        return None
    width, height = size
    x_ratio, y_ratio = STEAM_CHECKOUT_BACK_POINT_RATIO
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


def capture_output_dir_from_metadata(metadata: dict[str, Any]) -> Path:
    for key in ("image_path", "screenshot_path", "metadata_path"):
        path = local_artifact_path(str(metadata.get(key) or ""))
        if path:
            return path.parent if path.suffix else path
    return ROOT / "artifacts" / "qqma_recharge_runs" / "store_scans"


def capture_current_page_like(metadata: dict[str, Any]) -> dict[str, Any]:
    return infer_screen_id(enrich_metadata_with_ocr(capture_current_page(capture_output_dir_from_metadata(metadata))))


def wait_for_non_payment_page_after_steam_close(metadata: dict[str, Any]) -> dict[str, Any]:
    deadline = time.monotonic() + STEAM_POST_CANCEL_EXIT_TIMEOUT_SECONDS
    last_capture = metadata
    while time.monotonic() < deadline:
        refreshed = capture_current_page_like(metadata)
        last_capture = refreshed
        if logout_screen_id({}, refreshed) != "payment_page":
            return refreshed
        time.sleep(STEAM_POST_CANCEL_EXIT_POLL_SECONDS)
    return last_capture


def perform_post_checkout_reveal(
    payload: dict[str, Any],
    metadata: dict[str, Any],
    relative_point: list[int] | None,
    hwnd: int | None,
    *,
    payload_key: str,
) -> None:
    payload[payload_key] = {
        "wheel_delta": PAYMENT_AUTHORIZE_REVEAL_WHEEL_DELTA,
        "delay_seconds": POST_BUY_PAYMENT_REVEAL_DELAY_SECONDS,
        "execution_owner": "runner_same_operation",
        "reason": "after an in-game product-detail purchase action opens Steam checkout, wait briefly and run bounded reveal in the same runner operation",
    }
    time.sleep(POST_BUY_PAYMENT_REVEAL_DELAY_SECONDS)
    reveal_source = capture_current_page_like(metadata)
    reveal_relative_point = post_buy_payment_reveal_point(image_size(str(reveal_source.get("image_path") or "")))
    reveal_exec_point = (
        execution_absolute_point(reveal_source, reveal_relative_point or relative_point, hwnd=hwnd)
        if reveal_source
        else None
    )
    if reveal_exec_point and str(reveal_source.get("screen_id") or "") == "payment_page":
        scroll_window(reveal_exec_point, PAYMENT_AUTHORIZE_REVEAL_WHEEL_DELTA, hwnd=hwnd)
        time.sleep(0.4)
        post_reveal = capture_current_page_like(reveal_source)
        payload[payload_key]["executed"] = True
        payload[payload_key]["screen_id"] = str(post_reveal.get("screen_id") or reveal_source.get("screen_id") or "unknown")
        payload[payload_key]["screenshot_path"] = str(post_reveal.get("image_path") or reveal_source.get("image_path") or "")
    else:
        payload[payload_key]["executed"] = False
        payload[payload_key]["screen_id"] = str(reveal_source.get("screen_id") or "unknown")
        payload[payload_key]["screenshot_path"] = str(reveal_source.get("image_path") or "")


def execute_game_logout_sequence(
    metadata: dict[str, Any],
    decision: dict[str, Any],
    hwnd: int | None = None,
    *,
    force_initial_back: bool = False,
    min_back_clicks: int = 0,
) -> None:
    screen_id = logout_screen_id(decision, metadata)
    points = logout_sequence_points(decision, metadata)
    absolute_points = {name: execution_absolute_point(metadata, point, hwnd=hwnd) for name, point in points.items()}
    required_points = ("left_rail_scroll_start", "left_rail_scroll_end", "settings_gear", "disconnect_button")
    if not all(absolute_points.get(name) for name in ("garage_back_arrow", *required_points)):
        raise RuntimeError("window_rect missing for logout rail/settings sequence")
    back_clicks = planned_logout_return_back_clicks(
        screen_id,
        metadata,
        force_initial_back=force_initial_back,
        min_back_clicks=min_back_clicks,
    )
    for _ in range(back_clicks):
        click_point_repeated(absolute_points["garage_back_arrow"] or [], 1, hwnd=hwnd)
        time.sleep(GAME_LOGOUT_BACK_CAPTURE_DELAY_SECONDS)
    for _ in range(GAME_LOGOUT_LEFT_RAIL_SCROLL_REPEATS):
        drag_point(
            absolute_points["left_rail_scroll_start"] or [],
            absolute_points["left_rail_scroll_end"] or [],
            hwnd=hwnd,
        )
        time.sleep(GAME_LOGOUT_LEFT_RAIL_SCROLL_DELAY_SECONDS)
    click_point_repeated(absolute_points["settings_gear"] or [], 1, hwnd=hwnd)
    time.sleep(0.65)
    click_point_repeated(absolute_points["disconnect_button"] or [], 1, hwnd=hwnd)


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
    points = {
        "garage_back_arrow": point_from_decision(decision, "garage_back_arrow", size),
        "left_rail_scroll_start": default_logout_point("left_rail_scroll_start", size),
        "left_rail_scroll_end": default_logout_point("left_rail_scroll_end", size),
        "settings_gear": default_logout_point("settings_gear", size),
        "disconnect_button": default_logout_point("disconnect_button", size),
    }
    if logout_screen_id(decision, metadata) == "payment_page":
        points["payment_overlay_close"] = (
            point_from_decision(decision, "payment_overlay_close", size)
            or (
                steam_cancel_transaction_button_point(size)
                if steam_cancel_transaction_dialog_visible(metadata)
                else steam_checkout_escape_anchor_point(size)
            )
        )
    return points


def normalized_scroll_delta(decision: dict[str, Any], metadata: dict[str, Any]) -> int | None:
    value = decision.get("wheel_delta")
    if not isinstance(value, int):
        return None
    if decision.get("precise_scroll") is True:
        return int(value)
    sign = -1 if int(value) < 0 else 1
    return sign * max(abs(int(value)), DEFAULT_SCROLL_WHEEL_DELTA)


def bounded_view_adjust_delta(decision: dict[str, Any], metadata: dict[str, Any], blockers: list[str]) -> int | None:
    value = decision.get("wheel_delta")
    if not isinstance(value, int) or int(value) == 0:
        blockers.append("agent decision wheel_delta missing")
        return None
    screen_id = str(metadata.get("screen_id") or "unknown")
    limit = PAYMENT_VIEW_ADJUST_MAX_WHEEL_DELTA if screen_id == "payment_page" else VIEW_ADJUST_MAX_WHEEL_DELTA
    if abs(int(value)) > limit:
        blockers.append(f"adjust_view wheel_delta exceeds safe limit: {limit}")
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
    ensure_window_on_target_monitor(hwnd)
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
    return decision if isinstance(decision, dict) else {}


def normalize_select_product_decision(decision: dict[str, Any]) -> dict[str, Any]:
    if str(decision.get("screen_id") or "").strip() not in {"", "unknown"}:
        return decision
    if str(decision.get("product_name") or "").strip() and str(decision.get("price_text") or "").strip():
        normalized = dict(decision)
        normalized["screen_id"] = "shop_page"
        normalized["screen_inference_reason"] = "agent provided product name and price for a guarded select_product command"
        return normalized
    return decision


def normalize_confirm_payment_decision(decision: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(decision)
    if not str(normalized.get("product_name") or "").strip() and str(normalized.get("matched_product_name") or "").strip():
        normalized["product_name"] = str(normalized.get("matched_product_name") or "").strip()
    if not str(normalized.get("price_text") or "").strip():
        if str(normalized.get("matched_price_usd") or "").strip():
            normalized["price_text"] = f"${float(normalized['matched_price_usd']):.2f} USD"
        elif str(normalized.get("price_usd") or "").strip():
            normalized["price_text"] = f"${float(normalized['price_usd']):.2f} USD"
    return normalized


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
        decision.get("grid_cell") or decision.get("grid_cell_id") or decision.get("cell_id"),
    )
    if grid_point:
        return grid_point
    return None


def decision_screen_matches(decision: dict[str, Any], metadata: dict[str, Any], blockers: list[str]) -> None:
    expected_screen = str(decision.get("screen_id") or "").strip()
    current_screen = str(metadata.get("screen_id") or "unknown")
    if not expected_screen or expected_screen == "unknown":
        if current_screen in {"lobby_page", "profile_page", "shop_page", "product_detail_page", "product_popup", "news_popup", "task_popup"}:
            decision["screen_id"] = current_screen
            expected_screen = current_screen
        else:
            blockers.append("agent decision screen_id missing")
            return
    inference = metadata.get("screen_inference") if isinstance(metadata.get("screen_inference"), dict) else {}
    if expected_screen != current_screen:
        metadata["screen_id"] = expected_screen
        metadata["screen_inference"] = {
            "method": "agent_decision_override",
            "confidence": 0.9,
            "anchors": [str(decision.get("reason") or "agent visual decision")],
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
    decision_variant = normalize_label(decision.get("variant_label"))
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


def agent_select_product_override_allowed(
    dispatch: dict[str, Any],
    command: dict[str, Any],
    metadata: dict[str, Any],
    decision: dict[str, Any],
    relative_point: list[int] | None,
) -> bool:
    if str(metadata.get("screen_id") or "") != "shop_page":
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


def agent_click_product_buy_override_allowed(
    dispatch: dict[str, Any],
    command: dict[str, Any],
    metadata: dict[str, Any],
    decision: dict[str, Any],
    relative_point: list[int] | None,
) -> bool:
    if str(metadata.get("screen_id") or "") == "payment_page":
        return False
    if not relative_point:
        return False
    dispatch_target = normalize_label(dispatch.get("target_product_name"))
    command_target = normalize_label(command.get("target_product_name"))
    decision_product = normalize_label(decision.get("product_name"))
    decision_variant = normalize_label(decision.get("variant_label"))
    target_matches = (
        labels_match(dispatch_target, command_target)
        or labels_match(dispatch_target, decision_product)
        or labels_match(dispatch_target, decision_variant)
    )
    if not dispatch_target or not target_matches:
        return False
    return _prices_equal(decision.get("price_text") or decision.get("price_usd"), _target_expected_price(dispatch))


def plan_payload_for_agent_decision(action: str, metadata: dict[str, Any], decision: dict[str, Any]) -> dict[str, Any]:
    return {
        "ok": True,
        "screen_id": str(metadata.get("screen_id") or "unknown"),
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


def agent_confirm_payment_override_allowed(
    dispatch: dict[str, Any],
    metadata: dict[str, Any],
    decision: dict[str, Any],
    relative_point: list[int] | None,
) -> bool:
    if str(metadata.get("screen_id") or "") != "payment_page":
        return False
    if not relative_point:
        return False
    if not dispatch_allows_live_final_execution(dispatch):
        return False
    dispatch_target = normalize_label(dispatch.get("target_product_name"))
    decision_product = normalize_label(decision.get("product_name"))
    if not labels_match(dispatch_target, decision_product):
        return False
    return _prices_equal(decision.get("price_text") or decision.get("price_usd"), _target_expected_price(dispatch))


def build_store_page_action(
    dispatch: dict[str, Any],
    command: dict[str, Any],
    metadata: dict[str, Any],
    *,
    execute: bool,
) -> StorePageAction:
    planner = load_module(PLANNER_PATH, "steam_wotb_purchase_planner_for_store_page_runner")
    metadata = infer_screen_id(enrich_metadata_with_ocr(dict(metadata)))
    action = str(command.get("action") or "").strip()
    decision = visual_decision(command)
    blockers: list[str] = []
    relative_point = None
    wheel_delta = None
    scroll_method = None
    selected_column = None
    requires_post_action_screenshot = True
    skip_click_execution = False
    payload: dict[str, Any]

    if action in {"continue_to_shop", "open_shop", "open_shop_category"}:
        decision_screen_matches(decision, metadata, blockers)
        if str(metadata.get("screen_id") or "") == "payment_page":
            blockers.append("payment_page forbids shop navigation actions; use reveal_payment_authorize, confirm_payment, or logout_account")
        relative_point = decision_relative_point(decision, metadata)
        selected_column = str(decision.get("target_category") or decision.get("selected_column") or "").strip() or None
        if not relative_point:
            blockers.append("agent decision relative_point missing")
        if str(dispatch.get("store_entry_hint") or "") != "garage_right_promo_panel":
            relative_point = normalize_lobby_shop_entry_point(action, metadata, relative_point)
        if str(metadata.get("screen_id") or "") == "shop_page" and top_right_shop_cart_entry_region(metadata, relative_point):
            blockers.append("already on shop_page; top-right cart is not a shop entry here, use scroll_store/select_product or an explicit left category point")
        payload = plan_payload_for_agent_decision(action, metadata, decision)
    elif action == "click_product_buy":
        decision_screen_matches(decision, metadata, blockers)
        validate_command_target(dispatch, command, decision, blockers)
        relative_point = decision_relative_point(decision, metadata)
        if not relative_point:
            blockers.append("agent decision relative_point missing")
        visual_buy_point = green_product_buy_button_point(str(metadata.get("image_path") or ""))
        if visual_buy_point:
            relative_point = visual_buy_point
        plan = planner.build_plan(dispatch, metadata_with_agent_candidate(metadata, decision))
        payload = asdict(plan)
        if payload.get("next_command") != "select_product" or not plan_has_usd_match(payload):
            if agent_click_product_buy_override_allowed(dispatch, command, metadata, decision, relative_point):
                payload = plan_payload_for_agent_decision(action, metadata, decision)
                payload["agent_decision_override"] = {
                    "reason": "QQMA verified the target product and USD price; agent decision overrides weak local visual screen classification before payment boundary",
                    "product_name": str(decision.get("product_name") or ""),
                    "variant_label": str(decision.get("variant_label") or ""),
                    "price_text": str(decision.get("price_text") or decision.get("price_usd") or ""),
                }
            else:
                blockers.append(f"planner did not verify product buy target: {payload.get('next_command')}")
        payload["post_buy_payment_reveal"] = {
            "wheel_delta": PAYMENT_AUTHORIZE_REVEAL_WHEEL_DELTA,
            "delay_seconds": POST_BUY_PAYMENT_REVEAL_DELAY_SECONDS,
            "execution_owner": "runner_same_operation",
            "reason": "after in-game buy click, wait briefly for Steam checkout and run bounded reveal in the same runner operation",
        }
    elif action == "select_product":
        decision = normalize_select_product_decision(decision)
        decision_screen_matches(decision, metadata, blockers)
        validate_command_target(dispatch, command, decision, blockers)
        relative_point = decision_relative_point(decision, metadata)
        if not relative_point:
            blockers.append("agent decision relative_point missing")
        plan = planner.build_plan(dispatch, metadata_with_agent_candidate(metadata, decision))
        payload = asdict(plan)
        if payload.get("next_command") != "select_product":
            if agent_select_product_override_allowed(dispatch, command, metadata, decision, relative_point):
                payload = plan_payload_for_agent_decision(action, metadata, decision)
                payload["agent_decision_override"] = {
                    "reason": "agent selected a visible target-matching shop card; details/payment pages must still verify price and final authorization",
                    "product_name": str(decision.get("product_name") or ""),
                    "variant_label": str(decision.get("variant_label") or ""),
                    "requires_later_price_verification": True,
                }
            else:
                blockers.append(f"planner did not authorize product selection: {payload.get('next_command')}")
        requires_post_action_screenshot = False
    elif action == "select_product_variant":
        decision_screen_matches(decision, metadata, blockers)
        validate_command_target(dispatch, command, decision, blockers)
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
        decision_screen_matches(decision, metadata, blockers)
        validate_command_target(dispatch, command, decision, blockers)
        direction = str(decision.get("direction") or "next").strip().lower()
        if direction not in DETAIL_PURCHASE_PAGE_SWITCH_DIRECTIONS:
            blockers.append("agent decision direction must be next or previous")
        if str(metadata.get("screen_id") or "") != "product_detail_page":
            blockers.append("switch_purchase_page requires product_detail_page")
        relative_point = decision_relative_point(decision, metadata) or detail_purchase_page_switch_point(str(metadata.get("image_path") or ""), direction)
        if not relative_point:
            blockers.append("purchase page switch control not visible")
        payload = plan_payload_for_agent_decision(action, metadata, decision)
        payload["purchase_page_switch"] = {
            "direction": direction,
            "target_product_name": str(dispatch.get("target_product_name") or ""),
        }
    elif action == "confirm_payment":
        decision = normalize_confirm_payment_decision(decision)
        decision_screen_matches(decision, metadata, blockers)
        validate_command_target(dispatch, command, decision, blockers)
        relative_point = decision_relative_point(decision, metadata)
        if not relative_point:
            blockers.append("agent decision relative_point missing")
        plan = planner.build_plan(dispatch, metadata_with_agent_candidate(metadata, decision))
        payload = asdict(plan)
        if payload.get("next_command") == "confirm_payment":
            payload["authorization_channel"] = "live_final_purchase_execution"
            if final_authorization_skip_click_requested(dispatch, command):
                payload["skip_click_execution"] = True
                skip_click_execution = True
        else:
            if agent_confirm_payment_override_allowed(dispatch, metadata, decision, relative_point):
                payload = plan_payload_for_agent_decision(action, metadata, decision)
                payload["authorization_channel"] = "agent_verified_payment_override"
                payload["agent_decision_override"] = {
                    "reason": "agent verified payment page target, USD price, and authorization control; final execution policy still applies",
                    "product_name": str(decision.get("product_name") or ""),
                    "price_text": str(decision.get("price_text") or decision.get("price_usd") or ""),
                }
                if final_authorization_skip_click_requested(dispatch, command):
                    payload["skip_click_execution"] = True
                    skip_click_execution = True
            else:
                blockers.append(f"planner did not authorize payment execution: {payload.get('next_command')}")
    elif action == "scroll_store":
        decision_screen_matches(decision, metadata, blockers)
        relative_point = decision_relative_point(decision, metadata) or candidate_relative_point({"relative_center": decision.get("scroll_origin")})
        if not relative_point:
            size = image_size(str(metadata.get("image_path") or ""))
            relative_point = [round(size[0] * 0.55), round(size[1] * 0.55)] if size else None
        wheel_delta = normalized_scroll_delta(decision, metadata)
        if wheel_delta is None:
            blockers.append("agent decision wheel_delta missing")
        if str(metadata.get("screen_id") or "") == "payment_page":
            blockers.append(PAYMENT_SCROLL_BLOCKER)
        scroll_method = "mouse_wheel"
        payload = plan_payload_for_agent_decision(action, metadata, decision)
    elif action == "adjust_view":
        decision_screen_matches(decision, metadata, blockers)
        relative_point = decision_relative_point(decision, metadata)
        if not relative_point:
            size = image_size(str(metadata.get("image_path") or ""))
            relative_point = [round(size[0] * 0.72), round(size[1] * 0.60)] if size else None
        if not relative_point:
            blockers.append("agent decision relative_point missing")
        wheel_delta = bounded_view_adjust_delta(decision, metadata, blockers)
        scroll_method = "manual_view_adjust"
        payload = plan_payload_for_agent_decision(action, metadata, decision)
    elif action == "return_to_shop":
        decision_screen_matches(decision, metadata, blockers)
        if str(metadata.get("screen_id") or "") not in {"product_detail_page", "product_page"}:
            blockers.append("return_to_shop requires product_detail_page")
        relative_point = decision_relative_point(decision, metadata)
        if not relative_point:
            relative_point = product_detail_back_point(image_size(str(metadata.get("image_path") or "")))
        if not relative_point:
            blockers.append("agent decision relative_point missing")
        payload = plan_payload_for_agent_decision(action, metadata, decision)
        requires_post_action_screenshot = True
    elif action == "reveal_payment_authorize":
        decision_screen_matches(decision, metadata, blockers)
        if str(metadata.get("screen_id") or "") != "payment_page":
            blockers.append("reveal_payment_authorize requires payment_page")
        relative_point = decision_relative_point(decision, metadata)
        if not relative_point:
            size = image_size(str(metadata.get("image_path") or ""))
            relative_point = [round(size[0] * 0.72), round(size[1] * 0.72)] if size else None
        if not relative_point:
            blockers.append("agent decision relative_point missing")
        requested_wheel_delta = int(decision.get("wheel_delta")) if isinstance(decision.get("wheel_delta"), int) else PAYMENT_AUTHORIZE_REVEAL_WHEEL_DELTA
        wheel_delta = requested_wheel_delta
        if requested_wheel_delta < PAYMENT_AUTHORIZE_REVEAL_WHEEL_DELTA:
            wheel_delta = PAYMENT_AUTHORIZE_REVEAL_WHEEL_DELTA
        if wheel_delta > 0:
            blockers.append("reveal_payment_authorize may only scroll down toward the authorization button")
        scroll_method = "payment_authorize_small_wheel"
        payload = plan_payload_for_agent_decision(action, metadata, decision)
    elif action == "logout_account":
        screen_id = logout_screen_id(decision, metadata)
        points = logout_sequence_points(decision, metadata)
        if screen_id == "payment_page":
            relative_point = points.get("payment_overlay_close")
            required_points = ("payment_overlay_close",)
            logout_stage = "cancel_steam_transaction_confirm_then_game_logout" if steam_cancel_transaction_dialog_visible(metadata) else "cancel_steam_transaction_then_game_logout"
        else:
            relative_point = points.get("garage_back_arrow")
            required_points = ("garage_back_arrow", "left_rail_scroll_start", "left_rail_scroll_end", "settings_gear", "disconnect_button")
            logout_stage = "game_logout_sequence"
        missing = [name for name in required_points if not points.get(name)]
        if missing:
            blockers.append(f"logout sequence points missing: {', '.join(missing)}")
        payload = plan_payload_for_agent_decision(action, metadata, decision)
        payload["logout_stage"] = logout_stage
        payload["logout_input_method"] = "mouse_click" if logout_stage.startswith("cancel_steam_transaction_confirm") else "escape_key_then_cancel_button"
        payload["logout_sequence"] = points
        if screen_id == "payment_page":
            logout_min_back_clicks = 0
            logout_force_initial_back = False
        else:
            inference = metadata.get("screen_inference") if isinstance(metadata.get("screen_inference"), dict) else {}
            logout_force_initial_back = bool(decision.get("force_initial_back")) or str(inference.get("method") or "") == "window_capture_fallback"
            logout_min_back_clicks = logout_uncertain_screen_min_back_clicks(metadata)
        payload["logout_return_back_clicks"] = planned_logout_return_back_clicks(
            screen_id,
            metadata,
            force_initial_back=logout_force_initial_back,
            min_back_clicks=logout_min_back_clicks,
        )
        if logout_min_back_clicks:
            payload["logout_min_back_clicks"] = logout_min_back_clicks
        if screen_id == "payment_page":
            payload["post_steam_close_logout_delay_seconds"] = STEAM_POST_CANCEL_LOGOUT_DELAY_SECONDS
        requires_post_action_screenshot = True
    else:
        blockers.append(f"unsupported store page action: {action}")
        payload = plan_payload_for_agent_decision(action or "unsupported", metadata, decision)

    point = absolute_point(metadata, relative_point)
    if relative_point and not point:
        blockers.append("window_rect missing for absolute point")
    executed = False
    if execute and not blockers and not skip_click_execution:
        hwnd = focus_window(str(metadata.get("window_title") or "Blitz"))
        time.sleep(0.2)
        if action == "logout_account":
            points = logout_sequence_points(decision, metadata)
            screen_id = logout_screen_id(decision, metadata)
            if screen_id == "payment_page":
                cancel_transaction_clicked = False
                if decision.get("payment_overlay_close") or steam_cancel_transaction_dialog_visible(metadata):
                    absolute_overlay_close = (
                        absolute_point(metadata, points.get("payment_overlay_close"))
                        if decision.get("payment_overlay_close")
                        else execution_absolute_point(metadata, points.get("payment_overlay_close"), hwnd=hwnd)
                    )
                    if not absolute_overlay_close:
                        raise RuntimeError("window_rect missing for payment overlay close")
                    click_point_repeated(absolute_overlay_close, int(decision.get("click_count") or 1), hwnd=hwnd)
                    cancel_transaction_clicked = True
                else:
                    press_escape(hwnd=hwnd)
                    time.sleep(STEAM_CANCEL_DIALOG_APPEAR_DELAY_SECONDS)
                    refreshed = capture_current_page_like(metadata)
                    if steam_cancel_transaction_dialog_visible(refreshed):
                        refreshed_points = logout_sequence_points({"screen_id": "payment_page"}, refreshed)
                        cancel_point = execution_absolute_point(
                            refreshed,
                            refreshed_points.get("payment_overlay_close"),
                            hwnd=hwnd,
                        )
                        if not cancel_point:
                            raise RuntimeError("window_rect missing for Steam cancel transaction button")
                        click_point_repeated(cancel_point, 1, hwnd=hwnd)
                        cancel_transaction_clicked = True
                time.sleep(0.85)
                if cancel_transaction_clicked:
                    post_cancel_metadata = wait_for_non_payment_page_after_steam_close(metadata)
                    if logout_screen_id({}, post_cancel_metadata) == "payment_page":
                        raise RuntimeError("Steam checkout still visible after cancel transaction; refusing to mark logout complete")
                    time.sleep(STEAM_POST_CANCEL_LOGOUT_DELAY_SECONDS)
                    execute_game_logout_sequence(
                        post_cancel_metadata,
                        {},
                        hwnd=hwnd,
                        force_initial_back=True,
                        min_back_clicks=POST_STEAM_CLOSE_MIN_BACK_CLICKS,
                    )
            else:
                inference = metadata.get("screen_inference") if isinstance(metadata.get("screen_inference"), dict) else {}
                force_initial_back = bool(decision.get("force_initial_back")) or str(inference.get("method") or "") == "window_capture_fallback"
                execute_game_logout_sequence(
                    metadata,
                    decision,
                    hwnd=hwnd,
                    force_initial_back=force_initial_back,
                    min_back_clicks=logout_uncertain_screen_min_back_clicks(metadata),
                )
        elif action in {"adjust_view", "scroll_store", "reveal_payment_authorize"}:
            assert wheel_delta is not None
            exec_point = execution_absolute_point(metadata, relative_point, hwnd=hwnd)
            assert exec_point is not None
            scroll_window(exec_point, wheel_delta, hwnd=hwnd)
        else:
            exec_point = execution_absolute_point(metadata, relative_point, hwnd=hwnd)
            assert exec_point is not None
            click_point_repeated(exec_point, 1, hwnd=hwnd)
            if action == "click_product_buy":
                perform_post_checkout_reveal(payload, metadata, relative_point, hwnd, payload_key="post_buy_payment_reveal")
            elif action == "select_product_variant":
                perform_post_checkout_reveal(payload, metadata, relative_point, hwnd, payload_key="post_variant_payment_reveal")
        executed = True

    return StorePageAction(
        ok=not blockers,
        action=action,
        screen_id=str(metadata.get("screen_id") or payload.get("screen_id") or "unknown"),
        purchase_plan=payload,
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
