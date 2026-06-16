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
STEAM_CHECKOUT_CANCEL_POINT_RATIO = (0.192, 0.772)
PRODUCT_DETAIL_BACK_POINT_RATIO = (0.076, 0.152)
PRICE_TOKEN_RE = re.compile(r"(?:US\$|\$|USD\s*)(\d+(?:\.\d{1,2})?)|(\d+(?:\.\d{1,2})?)\s*(?:USD|美元)", re.I)
GOLD_AMOUNT_TOKEN_RE = re.compile(r"(?<!\d)(\d{3,6})(?!\d)")
VARIANT_QUANTITY_TOKEN_RE = re.compile(r"^(?:x|X|×|乘|[*])\s*(\d{1,3})$")
DETAIL_PURCHASE_PAGE_SWITCH_DIRECTIONS = {"next", "previous"}
SHOP_CATEGORY_SLOTS = (
    ("hot", "当红爆款"),
    ("discount", "优惠"),
    ("resource", "资源"),
    ("tank", "坦克"),
    ("gold", "金币"),
    ("premium", "高级账号"),
    ("container", "集装箱"),
)
SHOP_CATEGORY_Y_FRACTIONS = (0.233, 0.313, 0.406, 0.489, 0.587, 0.679, 0.770)
SHOP_CATEGORY_ALIASES = {
    "hot": "hot",
    "当红爆款": "hot",
    "discount": "discount",
    "优惠": "discount",
    "offer": "discount",
    "offers": "discount",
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
    try:
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
        width, height = image.size
        crop = image.crop((round(width * 0.88), 0, width, round(height * 0.16)))
        green = 0
        for red, green_value, blue in crop.getdata():
            if green_value > 130 and red < 80 and blue < 100:
                green += 1
        return green > 1500
    except Exception:
        return False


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
        dark_panel = 0
        green_button = 0
        for red, green, blue in buy_band.getdata():
            if red < 35 and green < 35 and blue < 35:
                dark_panel += 1
            if green > 120 and red < 90 and blue < 90:
                green_button += 1
        area = buy_band.width * buy_band.height
        return dark_panel > area * 0.35 and green_button > area * 0.08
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
    if looks_like_product_detail_frame(image_path):
        metadata["screen_id"] = "product_detail_page"
        metadata["screen_inference"] = {"method": "visual_product_detail_frame", "confidence": 0.68, "anchors": ["green_buy_button", "dark_product_panel"]}
        return metadata
    text = " ".join(str(metadata.get(key) or "") for key in ("ocr_text", "note", "product_name", "price_text"))
    if text.strip():
        recognizer = load_module(RECOGNIZER_PATH, "steam_wotb_screen_recognizer_for_store_page_runner")
        screen_id, confidence, anchors = recognizer.classify_text(text)
        if screen_id != "unknown" and confidence >= 0.5:
            metadata["screen_id"] = screen_id
            metadata["screen_inference"] = {"method": "ocr_keywords", "confidence": confidence, "anchors": anchors}
            return metadata
    if looks_like_store_frame(image_path) and not has_green_cart_anchor(image_path):
        metadata["screen_id"] = "shop_page"
        metadata["screen_inference"] = {"method": "visual_store_frame", "confidence": 0.55, "anchors": ["dark_header", "store_tabs"]}
        return metadata
    if looks_like_steam_checkout_frame(image_path):
        metadata["screen_id"] = "payment_page"
        metadata["screen_inference"] = {"method": "visual_steam_checkout_frame", "confidence": 0.65, "anchors": ["steam_browser_toolbar", "steam_blue_checkout_panel"]}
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

    win32api.SetCursorPos((int(point[0]), int(point[1])))
    win32api.mouse_event(win32con.MOUSEEVENTF_WHEEL, 0, 0, int(wheel_delta), 0)


def point_from_decision(decision: dict[str, Any], name: str, size: tuple[int, int] | None) -> list[int] | None:
    value = decision.get(name)
    if isinstance(value, list) and len(value) == 2:
        try:
            return [int(round(float(value[0]))), int(round(float(value[1])))]
        except (TypeError, ValueError):
            return None
    if not size:
        return None
    width, height = size
    defaults = {
        "garage_back_arrow": [round(width * 0.035), round(height * 0.045)],
        "left_rail_expand": [round(width * 0.049), round(height * 0.972)],
        "settings_gear": [round(width * 0.055), round(height * 0.945)],
        "disconnect_button": [round(width * 0.825), round(height * 0.645)],
    }
    return defaults.get(name)


def product_detail_back_point(size: tuple[int, int] | None) -> list[int] | None:
    if not size:
        return None
    width, height = size
    x_ratio, y_ratio = PRODUCT_DETAIL_BACK_POINT_RATIO
    return [round(width * x_ratio), round(height * y_ratio)]


def logout_return_back_clicks(screen_id: str) -> int:
    if screen_id == "payment_page":
        return 2
    if screen_id in {"product_detail_page", "product_page"}:
        return 2
    if screen_id == "shop_page":
        return 1
    return 1


def logout_screen_id(decision: dict[str, Any], metadata: dict[str, Any]) -> str:
    decision_screen_id = str(decision.get("screen_id") or "").strip()
    metadata_screen_id = str(metadata.get("screen_id") or "unknown").strip()
    if decision_screen_id == "payment_page":
        return "payment_page"
    return metadata_screen_id


def steam_checkout_cancel_point(size: tuple[int, int] | None) -> list[int] | None:
    if not size:
        return None
    width, height = size
    x_ratio, y_ratio = STEAM_CHECKOUT_CANCEL_POINT_RATIO
    return [round(width * x_ratio), round(height * y_ratio)]


def logout_sequence_points(decision: dict[str, Any], metadata: dict[str, Any]) -> dict[str, list[int] | None]:
    size = image_size(str(metadata.get("image_path") or ""))
    points = {
        name: point_from_decision(decision, name, size)
        for name in ("garage_back_arrow", "left_rail_expand", "settings_gear", "disconnect_button")
    }
    if logout_screen_id(decision, metadata) == "payment_page":
        points["payment_overlay_close"] = point_from_decision(decision, "payment_overlay_close", size) or steam_checkout_cancel_point(size)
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
    return hwnd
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


def decision_relative_point(decision: dict[str, Any]) -> list[int] | None:
    value = decision.get("relative_point") or decision.get("center") or decision.get("click_point")
    if isinstance(value, list) and len(value) == 2:
        return [int(value[0]), int(value[1])]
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
        blockers.append("agent decision screen_id missing")
        return
    inference = metadata.get("screen_inference") if isinstance(metadata.get("screen_inference"), dict) else {}
    if current_screen == "payment_page" and expected_screen != "payment_page":
        blockers.append("agent decision cannot override payment_page hard-stop boundary")
        return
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
    point = decision_relative_point(decision)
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
    command_target = normalize_label(command.get("target_product_name") or decision.get("requested_product_name"))
    decision_product = normalize_label(decision.get("product_name"))
    decision_variant = normalize_label(decision.get("variant_label"))
    if not command_target:
        blockers.append("command target_product_name missing for product/payment action")
    elif dispatch_target != command_target:
        blockers.append("command target_product_name does not match dispatch target_product_name")
    if decision_product and command_target and not labels_match(command_target, decision_product):
        blockers.append("agent decision product_name does not match command target_product_name")
    if decision_variant and command_target and not labels_match(command_target, decision_variant):
        blockers.append("agent decision variant_label does not match command target_product_name")
    if lucky_variant_label(command_target):
        evidence = [value for value in (decision_product, decision_variant) if value]
        if not any(labels_match(command_target, value) for value in evidence):
            blockers.append("exact lucky variant evidence missing from agent decision")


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
        relative_point = decision_relative_point(decision)
        selected_column = str(decision.get("target_category") or decision.get("selected_column") or "").strip() or None
        if not relative_point:
            blockers.append("agent decision relative_point missing")
        payload = plan_payload_for_agent_decision(action, metadata, decision)
    elif action == "click_product_buy":
        decision_screen_matches(decision, metadata, blockers)
        validate_command_target(dispatch, command, decision, blockers)
        relative_point = decision_relative_point(decision)
        if not relative_point:
            blockers.append("agent decision relative_point missing")
        visual_buy_point = green_product_buy_button_point(str(metadata.get("image_path") or ""))
        if visual_buy_point:
            relative_point = visual_buy_point
        plan = planner.build_plan(dispatch, metadata_with_agent_candidate(metadata, decision))
        payload = asdict(plan)
        if payload.get("next_command") != "select_product" or not plan_has_usd_match(payload):
            blockers.append(f"planner did not verify product buy target: {payload.get('next_command')}")
    elif action == "select_product":
        decision = normalize_select_product_decision(decision)
        decision_screen_matches(decision, metadata, blockers)
        validate_command_target(dispatch, command, decision, blockers)
        relative_point = decision_relative_point(decision)
        if not relative_point:
            blockers.append("agent decision relative_point missing")
        plan = planner.build_plan(dispatch, metadata_with_agent_candidate(metadata, decision))
        payload = asdict(plan)
        if payload.get("next_command") != "select_product":
            blockers.append(f"planner did not authorize product selection: {payload.get('next_command')}")
        requires_post_action_screenshot = False
    elif action == "select_product_variant":
        decision_screen_matches(decision, metadata, blockers)
        validate_command_target(dispatch, command, decision, blockers)
        relative_point = decision_relative_point(decision)
        if not relative_point:
            blockers.append("agent decision relative_point missing")
        if not str(decision.get("variant_label") or "").strip():
            blockers.append("agent decision variant_label missing")
        if not _prices_equal(decision.get("price_text"), _target_expected_price(dispatch)):
            blockers.append("agent decision price_text does not match expected/max USD price")
        payload = plan_payload_for_agent_decision(action, metadata, decision)
    elif action == "switch_purchase_page":
        decision_screen_matches(decision, metadata, blockers)
        validate_command_target(dispatch, command, decision, blockers)
        direction = str(decision.get("direction") or "next").strip().lower()
        if direction not in DETAIL_PURCHASE_PAGE_SWITCH_DIRECTIONS:
            blockers.append("agent decision direction must be next or previous")
        if str(metadata.get("screen_id") or "") != "product_detail_page":
            blockers.append("switch_purchase_page requires product_detail_page")
        relative_point = decision_relative_point(decision) or detail_purchase_page_switch_point(str(metadata.get("image_path") or ""), direction)
        if not relative_point:
            blockers.append("purchase page switch control not visible")
        payload = plan_payload_for_agent_decision(action, metadata, decision)
        payload["purchase_page_switch"] = {
            "direction": direction,
            "target_product_name": str(dispatch.get("target_product_name") or ""),
        }
    elif action == "confirm_payment":
        decision_screen_matches(decision, metadata, blockers)
        validate_command_target(dispatch, command, decision, blockers)
        relative_point = decision_relative_point(decision)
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
            blockers.append(f"planner did not authorize payment execution: {payload.get('next_command')}")
    elif action == "scroll_store":
        decision_screen_matches(decision, metadata, blockers)
        relative_point = decision_relative_point(decision) or candidate_relative_point({"relative_center": decision.get("scroll_origin")})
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
        relative_point = decision_relative_point(decision)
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
        relative_point = decision_relative_point(decision)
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
        relative_point = decision_relative_point(decision)
        if not relative_point:
            size = image_size(str(metadata.get("image_path") or ""))
            relative_point = [round(size[0] * 0.72), round(size[1] * 0.72)] if size else None
        if not relative_point:
            blockers.append("agent decision relative_point missing")
        wheel_delta = int(decision.get("wheel_delta")) if isinstance(decision.get("wheel_delta"), int) else PAYMENT_AUTHORIZE_REVEAL_WHEEL_DELTA
        if wheel_delta < PAYMENT_AUTHORIZE_REVEAL_WHEEL_DELTA:
            blockers.append("reveal_payment_authorize wheel_delta exceeds safe small-step limit")
        if wheel_delta > 0:
            blockers.append("reveal_payment_authorize may only scroll down toward the authorization button")
        scroll_method = "payment_authorize_small_wheel"
        payload = plan_payload_for_agent_decision(action, metadata, decision)
    elif action == "logout_account":
        screen_id = logout_screen_id(decision, metadata)
        points = logout_sequence_points(decision, metadata)
        relative_point = points.get("garage_back_arrow")
        missing = [name for name, point in points.items() if not point]
        if missing:
            blockers.append(f"logout sequence points missing: {', '.join(missing)}")
        payload = plan_payload_for_agent_decision(action, metadata, decision)
        payload["logout_sequence"] = points
        payload["logout_return_back_clicks"] = logout_return_back_clicks(screen_id)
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
            absolute_points = {name: absolute_point(metadata, point) for name, point in points.items()}
            if not all(absolute_points.values()):
                raise RuntimeError("window_rect missing for logout sequence")
            if logout_screen_id(decision, metadata) == "payment_page":
                click_point_repeated(absolute_points["payment_overlay_close"] or [], 1, hwnd=hwnd)
                time.sleep(0.85)
            for _ in range(logout_return_back_clicks(logout_screen_id(decision, metadata))):
                click_point_repeated(absolute_points["garage_back_arrow"] or [], 1, hwnd=hwnd)
                time.sleep(0.65)
            click_point_repeated(absolute_points["left_rail_expand"] or [], 1, hwnd=hwnd)
            time.sleep(0.35)
            click_point_repeated(absolute_points["settings_gear"] or [], 1, hwnd=hwnd)
            time.sleep(0.65)
            click_point_repeated(absolute_points["disconnect_button"] or [], 1, hwnd=hwnd)
        elif action in {"adjust_view", "scroll_store", "reveal_payment_authorize"}:
            assert wheel_delta is not None
            assert point is not None
            scroll_window(point, wheel_delta, hwnd=hwnd)
        else:
            assert point is not None
            click_point_repeated(point, 1, hwnd=hwnd)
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
