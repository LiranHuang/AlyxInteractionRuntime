#!/usr/bin/env python3
"""Build targeted local-vision OCR samples from WOTB recharge screenshots."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
STORE_RUNNER_PATH = ROOT / "scripts/steam_wotb_store_page_runner.py"
DEFAULT_SCAN_ROOT = ROOT / "artifacts/qqma_recharge_runs/store_scans"
DEFAULT_OUTPUT = ROOT / "artifacts/qqma_recharge_runs/vision_training/manifest.jsonl"


def load_store_runner():
    spec = importlib.util.spec_from_file_location("steam_wotb_store_page_runner_for_dataset", STORE_RUNNER_PATH)
    if not spec or not spec.loader:
        raise RuntimeError(f"cannot load {STORE_RUNNER_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def load_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def iter_screenshots(scan_root: Path) -> list[Path]:
    if not scan_root.exists():
        return []
    return sorted(scan_root.glob("*.png"), key=lambda path: path.stat().st_mtime)


def sample_from_image(runner: Any, image_path: Path) -> dict[str, Any]:
    metadata_path = image_path.with_suffix(".json")
    metadata = load_json(metadata_path)
    metadata.setdefault("image_path", str(image_path))
    enriched = runner.enrich_metadata_with_ocr(dict(metadata))
    products = enriched.get("products") if isinstance(enriched.get("products"), list) else []
    prices = []
    for product in products:
        if isinstance(product, dict) and product.get("price_text"):
            prices.append(str(product["price_text"]))
    return {
        "image_path": str(image_path),
        "metadata_path": str(metadata_path) if metadata_path.exists() else "",
        "page_type": enriched.get("page_type") or enriched.get("page_type") or metadata.get("page_type") or metadata.get("page_type") or "unknown",
        "ocr_text": enriched.get("ocr_text") or "",
        "products": products,
        "price_texts": prices,
        "needs_label": not bool(products),
        "label_schema": "target_product_name, expected_usd_price, product_bbox, negative_reason",
    }


def write_manifest(samples: list[dict[str, Any]], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as fh:
        for sample in samples:
            fh.write(json.dumps(sample, ensure_ascii=False, sort_keys=True) + "\n")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scan-root", default=str(DEFAULT_SCAN_ROOT))
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--jobs", type=int, default=1)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    runner = load_store_runner()
    images = iter_screenshots(Path(args.scan_root))
    if args.offset > 0:
        images = images[: -args.offset]
    if args.limit > 0:
        images = images[-args.limit:]
    samples: list[dict[str, Any]] = []
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as fh:
        jobs = max(1, int(args.jobs or 1))
        if jobs == 1:
            for path in images:
                sample = sample_from_image(runner, path)
                samples.append(sample)
                fh.write(json.dumps(sample, ensure_ascii=False, sort_keys=True) + "\n")
                fh.flush()
        else:
            with ThreadPoolExecutor(max_workers=jobs) as executor:
                future_to_path = {executor.submit(sample_from_image, runner, path): path for path in images}
                for future in as_completed(future_to_path):
                    sample = future.result()
                    samples.append(sample)
                    fh.write(json.dumps(sample, ensure_ascii=False, sort_keys=True) + "\n")
                    fh.flush()
    labelled = sum(1 for sample in samples if sample.get("products"))
    print(json.dumps({
        "output": str(Path(args.output)),
        "samples": len(samples),
        "with_product_candidates": labelled,
        "needs_label": len(samples) - labelled,
    }, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
