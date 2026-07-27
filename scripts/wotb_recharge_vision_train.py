#!/usr/bin/env python3
"""Train an offline WOTB recharge vision candidate-quality calibrator."""

from __future__ import annotations

import argparse
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ANNOTATIONS = ROOT / "artifacts/qqma_recharge_runs/vision_training/annotations_20260707_batch100.jsonl"
DEFAULT_MODEL = ROOT / "artifacts/qqma_recharge_runs/vision_training/card_quality_calibrator_20260707.json"
HARD_NEGATIVE_TERMS = (
    "SPHT",
    "战令",
    "进阶战令",
    "任务战令",
    "集装箱",
    "container",
    "checkout",
    "steampowered",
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
SOURCE_HARD_NEGATIVE_TERMS = {"visual_ocr_gold_price_column"}


@dataclass
class TrainingExample:
    features: list[float]
    label: int
    label_name: str
    source: dict[str, Any]


FEATURE_NAMES = [
    "bbox_center_x",
    "bbox_center_y",
    "bbox_width",
    "bbox_height",
    "bbox_area",
    "title_norm_len",
    "title_symbol_ratio",
    "title_has_latin",
    "title_has_chinese",
    "title_hard_negative_term",
    "source_is_gold_price_column",
    "title_has_checkout_url",
    "price_value",
]


def load_rows(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def image_size(path: str) -> tuple[int, int]:
    try:
        from PIL import Image

        image = Image.open(path)
        return image.size
    except Exception:
        return (1298, 1007)


def parse_price(value: object) -> float:
    match = re.search(r"(\d+(?:\.\d{1,2})?)", str(value or ""))
    return float(match.group(1)) if match else 0.0


def title_features(value: object) -> tuple[float, float, float, float, float]:
    text = str(value or "")
    normalized = re.sub(r"[\W_]+", "", text, flags=re.UNICODE)
    symbol_count = sum(1 for char in text if not char.isalnum() and not "\u4e00" <= char <= "\u9fff" and not char.isspace())
    symbol_ratio = symbol_count / max(1, len(text))
    has_latin = 1.0 if re.search(r"[A-Za-z]", text) else 0.0
    has_chinese = 1.0 if re.search(r"[\u4e00-\u9fff]", text) else 0.0
    hard_negative = 1.0 if any(term.lower() in text.lower() for term in HARD_NEGATIVE_TERMS) else 0.0
    return (float(len(normalized)), symbol_ratio, has_latin, has_chinese, hard_negative)


def label_hard_gate_negative(label: dict[str, Any]) -> bool:
    source = str(label.get("source") or "")
    if source in SOURCE_HARD_NEGATIVE_TERMS:
        return True
    text = str(label.get("product_name") or "")
    lowered = text.lower()
    if any(term.lower() in lowered for term in HARD_NEGATIVE_TERMS):
        return True
    cjk_tokens = re.findall(r"[\u4e00-\u9fff]{2,}", text)
    latin_tokens = re.findall(r"[A-Za-z][A-Za-z0-9]{2,}", text)
    strong_latin = [token for token in latin_tokens if len(token) >= 4]
    product_marker = re.search(r"\b(?:[IVX]{1,4}|mk|action|tank|pack|bundle|container|gold|premium)\b", lowered)
    if cjk_tokens or product_marker:
        return False
    return len(strong_latin) < 3 or not any(len(token) >= 7 for token in strong_latin)


def build_examples(rows: list[dict[str, Any]]) -> list[TrainingExample]:
    examples: list[TrainingExample] = []
    for row in rows:
        width, height = image_size(str(row.get("image_path") or ""))
        for label in row.get("labels") or []:
            label_class = str(label.get("class") or "")
            if label_class not in {"usd_product_card", "hard_negative_usd_product_card"}:
                continue
            bbox = label.get("bbox")
            if not isinstance(bbox, list) or len(bbox) < 4:
                continue
            left, top, box_width, box_height = [float(value) for value in bbox[:4]]
            title_norm_len, symbol_ratio, has_latin, has_chinese, hard_negative = title_features(label.get("product_name"))
            source = str(label.get("source") or "")
            title_text = str(label.get("product_name") or "").lower()
            features = [
                (left + box_width / 2) / max(1.0, width),
                (top + box_height / 2) / max(1.0, height),
                box_width / max(1.0, width),
                box_height / max(1.0, height),
                (box_width * box_height) / max(1.0, width * height),
                title_norm_len / 80.0,
                symbol_ratio,
                has_latin,
                has_chinese,
                hard_negative,
                1.0 if source == "visual_ocr_gold_price_column" else 0.0,
                1.0 if any(term in title_text for term in ("http", "checkout", "steampowered", "approvetxn", "returnurl")) else 0.0,
                parse_price(label.get("price_text")) / 100.0,
            ]
            examples.append(TrainingExample(
                features=features,
                label=1 if label_class == "usd_product_card" else 0,
                label_name=label_class,
                source={"image_path": row.get("image_path"), "label": label},
            ))
    return examples


def train_logistic(examples: list[TrainingExample]) -> dict[str, Any]:
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import accuracy_score, confusion_matrix, precision_recall_fscore_support
    from sklearn.model_selection import StratifiedShuffleSplit

    x = [example.features for example in examples]
    y = [example.label for example in examples]
    split = StratifiedShuffleSplit(n_splits=1, test_size=0.25, random_state=20260707)
    train_index, test_index = next(split.split(x, y))
    x_train = [x[index] for index in train_index]
    y_train = [y[index] for index in train_index]
    x_test = [x[index] for index in test_index]
    y_test = [y[index] for index in test_index]
    model = LogisticRegression(class_weight="balanced", max_iter=1000, random_state=20260707)
    model.fit(x_train, y_train)
    predicted = model.predict(x_test)
    precision, recall, f1, _support = precision_recall_fscore_support(y_test, predicted, average="binary", zero_division=0)
    matrix = confusion_matrix(y_test, predicted, labels=[0, 1]).tolist()
    return {
        "kind": "sklearn_logistic_regression",
        "feature_names": FEATURE_NAMES,
        "classes": ["hard_negative_usd_product_card", "usd_product_card"],
        "intercept": [float(value) for value in model.intercept_],
        "coef": [[float(value) for value in row] for row in model.coef_],
        "train_size": len(train_index),
        "test_size": len(test_index),
        "metrics": {
            "accuracy": float(accuracy_score(y_test, predicted)),
            "precision": float(precision),
            "recall": float(recall),
            "f1": float(f1),
            "confusion_matrix_labels_0_1": matrix,
        },
    }


def train_fallback(examples: list[TrainingExample]) -> dict[str, Any]:
    positives = [example for example in examples if example.label == 1]
    negatives = [example for example in examples if example.label == 0]
    means = []
    for column in range(len(FEATURE_NAMES)):
        pos_mean = sum(example.features[column] for example in positives) / max(1, len(positives))
        neg_mean = sum(example.features[column] for example in negatives) / max(1, len(negatives))
        means.append({"feature": FEATURE_NAMES[column], "positive_mean": pos_mean, "negative_mean": neg_mean})
    return {
        "kind": "statistical_feature_summary",
        "feature_names": FEATURE_NAMES,
        "classes": ["hard_negative_usd_product_card", "usd_product_card"],
        "positive_count": len(positives),
        "negative_count": len(negatives),
        "feature_means": means,
        "metrics": {"accuracy": None, "precision": None, "recall": None, "f1": None},
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--annotations", default=str(DEFAULT_ANNOTATIONS))
    parser.add_argument("--output", default=str(DEFAULT_MODEL))
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    examples = build_examples(load_rows(Path(args.annotations)))
    if not examples:
        raise SystemExit("no training examples")
    try:
        model = train_logistic(examples)
    except Exception as exc:
        model = train_fallback(examples)
        model["fallback_reason"] = f"{type(exc).__name__}: {exc}"
    model["examples"] = len(examples)
    model["source_annotations"] = str(Path(args.annotations))
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(model, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({
        "output": str(output),
        "examples": len(examples),
        "kind": model["kind"],
        "metrics": model.get("metrics"),
    }, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
