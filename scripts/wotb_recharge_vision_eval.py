#!/usr/bin/env python3
"""Evaluate a WOTB recharge vision calibrator on labelled annotations."""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TRAIN_PATH = ROOT / "scripts/wotb_recharge_vision_train.py"
DEFAULT_MODEL = ROOT / "artifacts/qqma_recharge_runs/vision_training/card_quality_calibrator_20260707.json"


def load_train_module():
    spec = importlib.util.spec_from_file_location("wotb_recharge_vision_train_for_eval", TRAIN_PATH)
    if not spec or not spec.loader:
        raise RuntimeError(f"cannot load {TRAIN_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def sigmoid(value: float) -> float:
    return 1.0 / (1.0 + math.exp(-value))


def predict(model: dict, features: list[float]) -> tuple[int, float]:
    coef = model["coef"][0]
    intercept = float(model["intercept"][0])
    score = intercept + sum(float(weight) * float(value) for weight, value in zip(coef, features))
    probability = sigmoid(score)
    return (1 if probability >= 0.5 else 0, probability)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=str(DEFAULT_MODEL))
    parser.add_argument("--annotations", required=True)
    parser.add_argument("--output", required=True)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    train = load_train_module()
    model = json.loads(Path(args.model).read_text(encoding="utf-8"))
    examples = train.build_examples(train.load_rows(Path(args.annotations)))
    if not examples:
        raise SystemExit("no evaluation examples")
    tp = tn = fp = fn = 0
    predictions = []
    for example in examples:
        if train.label_hard_gate_negative(example.source.get("label") or {}):
            pred, probability = 0, 0.0
        else:
            pred, probability = predict(model, example.features)
        if example.label == 1 and pred == 1:
            tp += 1
        elif example.label == 0 and pred == 0:
            tn += 1
        elif example.label == 0 and pred == 1:
            fp += 1
        else:
            fn += 1
        predictions.append({
            "expected": example.label_name,
            "predicted": model["classes"][pred],
            "probability_usd_product_card": probability,
            "source": example.source,
        })
    total = tp + tn + fp + fn
    precision = tp / max(1, tp + fp)
    recall = tp / max(1, tp + fn)
    f1 = 2 * precision * recall / max(1e-9, precision + recall)
    report = {
        "model": str(Path(args.model)),
        "annotations": str(Path(args.annotations)),
        "examples": total,
        "metrics": {
            "accuracy": (tp + tn) / max(1, total),
            "precision": precision,
            "recall": recall,
            "f1": f1,
            "tp": tp,
            "tn": tn,
            "fp": fp,
            "fn": fn,
        },
        "predictions": predictions,
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("examples", "metrics")}, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
