#!/usr/bin/env python3
"""Replay current WOTB recharge vision hard gates over historical store screenshots."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
STORE_RUNNER_PATH = ROOT / "scripts/steam_wotb_store_page_runner.py"
DEFAULT_SCAN_ROOT = ROOT / "artifacts/qqma_recharge_runs/store_scans"
DEFAULT_OUTPUT_DIR = ROOT / "artifacts/qqma_recharge_runs/vision_training"


def load_store_runner():
    spec = importlib.util.spec_from_file_location("steam_wotb_store_page_runner_for_rule_replay", STORE_RUNNER_PATH)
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


def page_type_value(payload: dict[str, Any] | None, default: str = "unknown") -> str:
    if not isinstance(payload, dict):
        return default
    page_type = str(payload.get("page_type") or "").strip()
    return page_type or default


def iter_screenshots(scan_root: Path) -> list[Path]:
    if not scan_root.exists():
        return []
    return sorted(scan_root.glob("*.png"), key=lambda path: path.stat().st_mtime)


def replay_one(runner: Any, image_path: Path) -> dict[str, Any]:
    metadata_path = image_path.with_suffix(".json")
    metadata = load_json(metadata_path)
    metadata.setdefault("image_path", str(image_path))
    enriched = runner.enrich_metadata_with_ocr(dict(metadata))
    size = runner.image_size(str(image_path))
    words = enriched.get("ocr_words") if isinstance(enriched.get("ocr_words"), list) else []
    products = enriched.get("products") if isinstance(enriched.get("products"), list) else []
    rejections = runner.visual_shop_product_candidate_rejections_from_ocr_words(words, image_size_value=size)
    infer = getattr(runner, "infer_page_type", None)
    if not callable(infer):
        raise AttributeError("store runner missing infer_page_type")
    screen = infer(dict(enriched))
    return {
        "image_path": str(image_path),
        "metadata_path": str(metadata_path) if metadata_path.exists() else "",
        "page_type": page_type_value(screen, default=page_type_value(enriched)),
        "kept_products": products,
        "kept_count": len(products),
        "rejections": rejections,
        "rejection_count": len(rejections),
        "ocr_word_count": len(words),
        "blockers": list(screen.get("blockers") or enriched.get("blockers") or []),
    }


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    rejection_reasons: Counter[str] = Counter()
    kept_sources: Counter[str] = Counter()
    blocker_reasons: Counter[str] = Counter()
    page_types: Counter[str] = Counter()
    examples_by_reason: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        page_types[str(record.get("page_type") or "unknown")] += 1
        for product in record.get("kept_products") or []:
            kept_sources[str(product.get("source") or "unknown")] += 1
        for rejection in record.get("rejections") or []:
            reason = str(rejection.get("reason") or "unknown")
            rejection_reasons[reason] += 1
            examples_by_reason.setdefault(reason, [])
            if len(examples_by_reason[reason]) < 5:
                examples_by_reason[reason].append({
                    "image_path": record.get("image_path"),
                    "product_name": rejection.get("product_name") or rejection.get("text") or "",
                    "price_text": rejection.get("price_text") or "",
                })
        for blocker in record.get("blockers") or []:
            blocker_reasons[str(blocker)] += 1
    return {
        "samples": len(records),
        "with_kept_products": sum(1 for record in records if record.get("kept_count")),
        "kept_products": sum(int(record.get("kept_count") or 0) for record in records),
        "rejected_candidates": sum(int(record.get("rejection_count") or 0) for record in records),
        "page_types": dict(page_types.most_common()),
        "kept_sources": dict(kept_sources.most_common()),
        "rejection_reasons": dict(rejection_reasons.most_common()),
        "blocker_reasons": dict(blocker_reasons.most_common()),
        "examples_by_rejection_reason": examples_by_reason,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scan-root", default=str(DEFAULT_SCAN_ROOT))
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    parser.add_argument("--name", default="rule_replay")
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
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    detail_path = output_dir / f"{args.name}.jsonl"
    summary_path = output_dir / f"{args.name}_summary.json"
    records: list[dict[str, Any]] = []
    jobs = max(1, int(args.jobs or 1))
    with detail_path.open("w", encoding="utf-8") as fh:
        if jobs == 1:
            for image_path in images:
                record = replay_one(runner, image_path)
                records.append(record)
                fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
                fh.flush()
        else:
            with ThreadPoolExecutor(max_workers=jobs) as executor:
                future_to_path = {executor.submit(replay_one, runner, image_path): image_path for image_path in images}
                for future in as_completed(future_to_path):
                    record = future.result()
                    records.append(record)
                    fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
                    fh.flush()
    summary = summarize(records)
    summary["detail_path"] = str(detail_path)
    summary["summary_path"] = str(summary_path)
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
