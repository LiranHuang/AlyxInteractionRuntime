#!/usr/bin/env python3
"""Batch-recognize Steam WOTB M1 samples.

This script is read-only over screenshots/metadata. It produces a recognition
summary and never controls Steam, WOTB, mouse, keyboard, login, or payment.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


DEFAULT_PATTERNS = ("*.json", "*.png", "*.jpg", "*.jpeg", "*.bmp")
DERIVED_SAMPLE_MARKERS = ("_grid", "grid_", "_overlay", "overlay_", "recognition_summary")


def sample_paths(root: Path) -> list[Path]:
    metadata_paths: list[Path] = []
    image_paths: list[Path] = []
    for pattern in DEFAULT_PATTERNS:
        for path in root.glob(pattern):
            if is_derived_artifact(path):
                continue
            if path.suffix.lower() == ".json":
                metadata_paths.append(path)
            else:
                image_paths.append(path)
    metadata_stems = {path.stem for path in metadata_paths}
    image_paths = [path for path in image_paths if path.stem not in metadata_stems]
    return sorted(set(metadata_paths + image_paths))


def is_derived_artifact(path: Path) -> bool:
    name = path.stem.lower()
    return any(marker in name for marker in DERIVED_SAMPLE_MARKERS)


def recognize_sample(script_path: Path, sample: Path) -> dict:
    result = subprocess.run(
        [sys.executable, str(script_path), str(sample)],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        observation = json.loads(result.stdout)
    except json.JSONDecodeError:
        observation = {
            "state": "M1_RECOGNIZE",
            "screen_id": "unknown",
            "confidence": 0.0,
            "anchors": [],
            "screenshot_ref": str(sample) if sample.suffix.lower() != ".json" else None,
            "metadata_ref": str(sample) if sample.suffix.lower() == ".json" else None,
            "method": "recognizer_error",
            "blockers": [result.stderr.strip() or result.stdout.strip() or "recognizer produced invalid JSON"],
        }
    observation["sample_path"] = str(sample)
    observation["recognizer_exit_code"] = int(result.returncode)
    return observation


def build_summary(samples_dir: Path) -> dict:
    recognizer = Path(__file__).with_name("steam_wotb_screen_recognizer.py")
    observations = [recognize_sample(recognizer, sample) for sample in sample_paths(samples_dir)]
    recognized = [item for item in observations if str(item.get("screen_id") or "unknown") != "unknown" and float(item.get("confidence") or 0) >= 0.5]
    unknown = [item for item in observations if item not in recognized]
    return {
        "ok": bool(observations) and not unknown,
        "samples_dir": str(samples_dir),
        "total": len(observations),
        "recognized": len(recognized),
        "unknown": len(unknown),
        "observations": observations,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Batch-recognize Steam/WOTB M1 sample files.")
    parser.add_argument("--samples-dir", default="artifacts/steam_wotb_samples")
    parser.add_argument("--output", default="artifacts/steam_wotb_recognition_summary_latest.json")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    summary = build_summary(Path(args.samples_dir))
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
