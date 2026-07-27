#!/usr/bin/env python3
"""Create first-pass annotations from WOTB recharge vision manifests."""

from __future__ import annotations

import argparse
import html
import json
import re
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT = ROOT / "artifacts/qqma_recharge_runs/vision_training/manifest_20260707_batch100.jsonl"
DEFAULT_OUTPUT = ROOT / "artifacts/qqma_recharge_runs/vision_training/annotations_20260707_batch100.jsonl"
DEFAULT_HTML = ROOT / "artifacts/qqma_recharge_runs/vision_training/review_20260707_batch100.html"
DEFAULT_CROP_DIR = ROOT / "artifacts/qqma_recharge_runs/vision_training/crops_20260707_batch100"
HARD_NEGATIVE_TERMS = (
    "SPHT",
    "战令",
    "进阶战令",
    "任务战令",
    "集装箱",
    "container",
    "Container",
    "checkout.steampowered.com",
    "approvetxn",
    "returnurl",
    "支付",
    "付款",
    "钱包",
    "payment",
    "wallet",
    "剩余",
    "remaining",
)
HARD_NEGATIVE_SOURCES = {"visual_ocr_gold_price_column"}


def load_rows(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def is_noisy_title(value: object) -> bool:
    text = str(value or "")
    if not text.strip():
        return True
    lowered = text.lower()
    if any(term in lowered for term in ("http", "https", "checkout", "steampowered", "approvetxn", "returnurl", "payment", "wallet", "remaining")):
        return True
    if any(term in text for term in ("支付", "付款", "钱包", "剩余")):
        return True
    normalized = re.sub(r"[\W_]+", "", text, flags=re.UNICODE)
    if len(normalized) < 4:
        return True
    symbol_count = sum(1 for char in text if not char.isalnum() and not "\u4e00" <= char <= "\u9fff" and not char.isspace())
    if symbol_count > max(5, len(text) * 0.28):
        return True
    cjk_tokens = re.findall(r"[\u4e00-\u9fff]{2,}", text)
    latin_tokens = re.findall(r"[A-Za-z][A-Za-z0-9]{2,}", text)
    strong_latin = [token for token in latin_tokens if len(token) >= 4]
    product_marker = re.search(r"\b(?:[IVX]{1,4}|mk|action|tank|pack|bundle|container|gold|premium)\b", lowered)
    if not cjk_tokens and not product_marker and not any(len(token) >= 7 for token in strong_latin):
        return True
    return False


def crop_product(image_path: Path, bbox: list[Any], crop_path: Path) -> str:
    try:
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
        left, top, width, height = [int(float(value)) for value in bbox[:4]]
        right = max(left + 1, left + width)
        bottom = max(top + 1, top + height)
        crop_path.parent.mkdir(parents=True, exist_ok=True)
        image.crop((left, top, right, bottom)).save(crop_path)
        return str(crop_path)
    except Exception:
        return ""


def annotate_row(row: dict[str, Any], index: int, crop_dir: Path) -> dict[str, Any]:
    labels: list[dict[str, Any]] = []
    raw = json.dumps(row, ensure_ascii=False)
    hard_negative = any(term in raw for term in HARD_NEGATIVE_TERMS)
    products = row.get("products") if isinstance(row.get("products"), list) else []
    for product_index, product in enumerate(products):
        if not isinstance(product, dict):
            continue
        bbox = product.get("bbox")
        if not isinstance(bbox, list) or len(bbox) < 4:
            continue
        product_name = str(product.get("product_name") or "")
        price_text = str(product.get("price_text") or "")
        product_source = str(product.get("source") or "")
        product_hard_negative = hard_negative or product_source in HARD_NEGATIVE_SOURCES or is_noisy_title(product_name)
        label_class = "hard_negative_usd_product_card" if product_hard_negative else "usd_product_card"
        crop_path = crop_product(
            Path(str(row.get("image_path") or "")),
            bbox,
            crop_dir / f"sample_{index:04d}_product_{product_index:02d}.png",
        )
        labels.append({
            "class": label_class,
            "bbox": [int(float(value)) for value in bbox[:4]],
            "product_name": product_name,
            "price_text": price_text,
            "crop_path": crop_path,
            "source": product_source or "manifest_product_candidate",
            "review_required": product_hard_negative,
        })
    return {
        "image_path": row.get("image_path") or "",
        "metadata_path": row.get("metadata_path") or "",
        "page_type": row.get("page_type") or row.get("page_type") or "unknown",
        "labels": labels,
        "tags": [
            tag
            for tag, enabled in (
                ("hard_negative", hard_negative),
                ("needs_review", not labels or any(label.get("review_required") for label in labels)),
                ("no_usd_product_candidate", not labels),
            )
            if enabled
        ],
        "label_source": "agent_auto_ocr_candidate_annotation_v1",
    }


def write_annotations(rows: list[dict[str, Any]], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows),
        encoding="utf-8",
    )


def write_review_html(rows: list[dict[str, Any]], html_path: Path) -> None:
    blocks = []
    for index, row in enumerate(rows):
        labels = row.get("labels") if isinstance(row.get("labels"), list) else []
        label_items = "".join(
            f"<li><code>{html.escape(label.get('class', ''))}</code> "
            f"{html.escape(label.get('product_name', ''))} "
            f"{html.escape(label.get('price_text', ''))} "
            f"bbox={html.escape(str(label.get('bbox', '')))} "
            f"review={html.escape(str(label.get('review_required', '')))}</li>"
            for label in labels
        ) or "<li><code>no_usd_product_candidate</code></li>"
        image_path = html.escape(str(row.get("image_path") or ""))
        tags = html.escape(", ".join(row.get("tags") or []))
        blocks.append(
            f"<section><h3>#{index:03d} {tags}</h3>"
            f"<img src=\"file://{image_path}\" loading=\"lazy\" />"
            f"<ul>{label_items}</ul></section>"
        )
    html_path.write_text(
        "<!doctype html><meta charset='utf-8'><title>WOTB Vision Review</title>"
        "<style>body{font-family:sans-serif}section{margin:24px 0;padding:12px;border:1px solid #ccc}"
        "img{max-width:720px;display:block}</style>"
        + "\n".join(blocks),
        encoding="utf-8",
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default=str(DEFAULT_INPUT))
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--html", default=str(DEFAULT_HTML))
    parser.add_argument("--crop-dir", default=str(DEFAULT_CROP_DIR))
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    rows = load_rows(Path(args.input))
    annotated = [annotate_row(row, index, Path(args.crop_dir)) for index, row in enumerate(rows)]
    write_annotations(annotated, Path(args.output))
    write_review_html(annotated, Path(args.html))
    labels = sum(len(row.get("labels") or []) for row in annotated)
    needs_review = sum(1 for row in annotated if "needs_review" in (row.get("tags") or []))
    hard_negative = sum(1 for row in annotated if "hard_negative" in (row.get("tags") or []))
    print(json.dumps({
        "annotations": str(Path(args.output)),
        "html": str(Path(args.html)),
        "samples": len(annotated),
        "labels": labels,
        "needs_review": needs_review,
        "hard_negative": hard_negative,
    }, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
