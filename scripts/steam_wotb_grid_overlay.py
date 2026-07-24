#!/usr/bin/env python3
"""Generate a grid overlay for Steam WOTB visual pointing.

This is an offline planning aid. It reads an image and writes a copy with a
grid overlay plus JSON cell coordinates. It does not control the pointer.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path

DEFAULT_GRID_ROWS = 16
DEFAULT_GRID_COLS = 24


@dataclass
class GridCell:
    id: str
    row: int
    col: int
    rect: list[int]
    center: list[int]


@dataclass
class GridReport:
    ok: bool
    source_image: str
    overlay_image: str | None
    grid_json: str | None
    rows: int
    cols: int
    cells: list[GridCell]
    blockers: list[str]


def build_cells(width: int, height: int, rows: int, cols: int) -> list[GridCell]:
    cells: list[GridCell] = []
    for row in range(rows):
        for col in range(cols):
            left = round(col * width / cols)
            top = round(row * height / rows)
            right = round((col + 1) * width / cols)
            bottom = round((row + 1) * height / rows)
            cells.append(
                GridCell(
                    id=f"R{row + 1:02d}C{col + 1:02d}",
                    row=row + 1,
                    col=col + 1,
                    rect=[left, top, right - left, bottom - top],
                    center=[round((left + right) / 2), round((top + bottom) / 2)],
                )
            )
    return cells


def draw_overlay(source: Path, output: Path, rows: int, cols: int) -> tuple[list[GridCell], list[str]]:
    blockers: list[str] = []
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception as exc:
        return [], [f"Pillow unavailable: {exc}"]

    try:
        image = Image.open(source).convert("RGB")
    except Exception as exc:
        return [], [f"Image open failed: {exc}"]

    width, height = image.size
    cells = build_cells(width, height, rows, cols)
    draw = ImageDraw.Draw(image, "RGBA")

    for cell in cells:
        left, top, cell_width, cell_height = cell.rect
        right = left + cell_width
        bottom = top + cell_height
        draw.rectangle((left, top, right, bottom), outline=(255, 220, 0, 180), width=1)
        draw.text((left + 4, top + 4), cell.id, fill=(255, 220, 0, 230), font=ImageFont.load_default())

    output.parent.mkdir(parents=True, exist_ok=True)
    image.save(output)
    return cells, blockers


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Create a grid overlay for a Steam/WOTB screenshot.")
    parser.add_argument("image")
    parser.add_argument("--rows", type=int, default=DEFAULT_GRID_ROWS)
    parser.add_argument("--cols", type=int, default=DEFAULT_GRID_COLS)
    parser.add_argument("--output", help="Overlay image output path.")
    parser.add_argument("--json-output", help="Grid JSON output path.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    source = Path(args.image)
    output = Path(args.output) if args.output else source.with_name(f"{source.stem}_grid{source.suffix}")
    json_output = Path(args.json_output) if args.json_output else source.with_name(f"{source.stem}_grid.json")

    cells, blockers = draw_overlay(source, output, args.rows, args.cols)
    ok = bool(cells) and not blockers
    report = GridReport(
        ok=ok,
        source_image=str(source),
        overlay_image=str(output) if ok else None,
        grid_json=str(json_output),
        rows=args.rows,
        cols=args.cols,
        cells=cells,
        blockers=blockers,
    )
    payload = asdict(report)
    json_output.parent.mkdir(parents=True, exist_ok=True)
    json_output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
