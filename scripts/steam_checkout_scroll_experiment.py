#!/usr/bin/env python3
"""Run local multi-path scroll experiments against the current Steam checkout window."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageChops


ROOT = Path(__file__).resolve().parents[1]
RUNNER_PATH = ROOT / "scripts" / "steam_wotb_store_page_runner.py"


def load_runner():
    spec = importlib.util.spec_from_file_location("steam_runner", RUNNER_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"runner script not found: {RUNNER_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["steam_runner"] = module
    spec.loader.exec_module(module)
    return module


def utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def to_abs(metadata: dict[str, Any], ratio: tuple[float, float], runner: Any, hwnd: int | None) -> list[int]:
    image_path = str(metadata.get("image_path") or "")
    width, height = runner.image_size(image_path)
    relative = [round(width * ratio[0]), round(height * ratio[1])]
    absolute = runner.execution_absolute_point(metadata, relative, hwnd=hwnd)
    if not absolute:
        raise RuntimeError(f"window_rect missing for ratio {ratio}")
    return [int(absolute[0]), int(absolute[1])]


def diff_report(before_path: str, after_path: str) -> dict[str, Any]:
    before = Image.open(before_path).convert("RGB")
    after = Image.open(after_path).convert("RGB")
    if before.size != after.size:
        after = after.resize(before.size)
    width, height = before.size
    crop_box = (
        round(width * 0.10),
        round(height * 0.18),
        round(width * 0.93),
        round(height * 0.94),
    )
    before_crop = before.crop(crop_box)
    after_crop = after.crop(crop_box)
    diff = ImageChops.difference(before_crop, after_crop)
    bbox = diff.getbbox()
    nonzero = 0
    total = before_crop.size[0] * before_crop.size[1]
    if bbox:
        pixels = diff.load()
        for y in range(before_crop.size[1]):
            for x in range(before_crop.size[0]):
                if pixels[x, y] != (0, 0, 0):
                    nonzero += 1
    changed_ratio = (nonzero / total) if total else 0.0
    return {
        "crop_box": list(crop_box),
        "changed_pixels": nonzero,
        "changed_ratio": round(changed_ratio, 6),
        "movement_verified": changed_ratio >= 0.01,
        "movement_signal": "pixel_diff" if changed_ratio >= 0.01 else "none",
    }


@dataclass
class AttemptResult:
    name: str
    description: str
    before_image_path: str
    after_image_path: str
    movement_verified: bool
    movement_signal: str
    changed_ratio: float
    changed_pixels: int
    action_points: dict[str, list[int]]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Validate which input path scrolls the current Steam checkout window.")
    parser.add_argument("--window-title", default="Steam")
    parser.add_argument("--output-dir", default="artifacts/steam_scroll_experiments")
    parser.add_argument("--settle-seconds", type=float, default=0.75)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    runner = load_runner()

    hwnd = runner.focus_window(args.window_title)
    if not hwnd:
        raise RuntimeError(f"no visible window matched title keyword: {args.window_title}")

    def capture(note: str) -> dict[str, Any]:
        metadata = runner.capture_current_page(output_dir)
        metadata["note"] = note
        return metadata

    def wheel_at(metadata: dict[str, Any], ratio: tuple[float, float], delta: int) -> dict[str, list[int]]:
        point = to_abs(metadata, ratio, runner, hwnd)
        runner.scroll_window(point, delta, hwnd=hwnd)
        return {"wheel_point": point}

    def click_then_wheel(metadata: dict[str, Any], ratio: tuple[float, float], delta: int) -> dict[str, list[int]]:
        point = to_abs(metadata, ratio, runner, hwnd)
        runner.click_point(point, hwnd=hwnd)
        time.sleep(0.15)
        runner.scroll_window(point, delta, hwnd=hwnd)
        return {"click_point": point, "wheel_point": point}

    def page_down_at(metadata: dict[str, Any], ratio: tuple[float, float]) -> dict[str, list[int]]:
        point = to_abs(metadata, ratio, runner, hwnd)
        runner.click_point(point, hwnd=hwnd)
        time.sleep(0.15)
        runner.press_page_down(hwnd=hwnd, repeat=1)
        return {"click_point": point}

    def drag_right_rail(metadata: dict[str, Any], start_ratio: tuple[float, float], end_ratio: tuple[float, float]) -> dict[str, list[int]]:
        start = to_abs(metadata, start_ratio, runner, hwnd)
        end = to_abs(metadata, end_ratio, runner, hwnd)
        runner.drag_point(start, end, hwnd=hwnd, steps=14)
        return {"drag_start": start, "drag_end": end}

    attempts: list[tuple[str, str, Callable[[dict[str, Any]], dict[str, list[int]]]]] = [
        ("wheel_center", "current canonical hover 50%x50% then wheel -360", lambda m: wheel_at(m, (0.50, 0.50), -360)),
        ("wheel_body_mid", "hover lower order-summary body center then wheel -360", lambda m: wheel_at(m, (0.52, 0.72), -360)),
        ("click_body_then_wheel", "click lower order-summary body then wheel -360", lambda m: click_then_wheel(m, (0.52, 0.72), -360)),
        ("wheel_right_rail_hover", "hover near right scroll rail then wheel -360", lambda m: wheel_at(m, (0.975, 0.56), -360)),
        ("click_right_rail_then_wheel", "click near right scroll rail then wheel -360", lambda m: click_then_wheel(m, (0.975, 0.56), -360)),
        ("page_down_after_body_click", "click lower body then PageDown", lambda m: page_down_at(m, (0.52, 0.72))),
        ("drag_right_rail", "drag near right scroll rail downward", lambda m: drag_right_rail(m, (0.984, 0.53), (0.984, 0.78))),
    ]

    results: list[AttemptResult] = []
    for name, description, action in attempts:
        before = capture(f"{name}_before")
        action_points = action(before)
        time.sleep(max(0.0, float(args.settle_seconds)))
        after = capture(f"{name}_after")
        report = diff_report(str(before.get("image_path") or ""), str(after.get("image_path") or ""))
        results.append(
            AttemptResult(
                name=name,
                description=description,
                before_image_path=str(before.get("image_path") or ""),
                after_image_path=str(after.get("image_path") or ""),
                movement_verified=bool(report["movement_verified"]),
                movement_signal=str(report["movement_signal"]),
                changed_ratio=float(report["changed_ratio"]),
                changed_pixels=int(report["changed_pixels"]),
                action_points=action_points,
            )
        )

    payload = {
        "ok": True,
        "window_title": args.window_title,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "results": [asdict(item) for item in results],
        "successful_paths": [item.name for item in results if item.movement_verified],
        "best_path": max(results, key=lambda item: item.changed_ratio).name if results else None,
    }
    report_path = output_dir / f"steam_checkout_scroll_experiment_{utc_stamp()}.json"
    report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    print(str(report_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
