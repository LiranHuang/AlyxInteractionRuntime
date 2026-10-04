#!/usr/bin/env python3
"""Generate a source-coordinate grid overlay for Steam WOTB visual pointing.

This offline planning aid never changes the source coordinate system: returned
cell rectangles and centers are relative to the unpadded input raster.  The
rendered image adds dark top/left gutters solely for readable row/column labels;
the source image begins at that visual padding offset.  It does not control the
pointer.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path

DEFAULT_GRID_ROWS = 16
DEFAULT_GRID_COLS = 24
GUTTER_BACKGROUND = (18, 23, 32)
GRID_LINE = (255, 220, 0, 72)
HEADER_TEXT = (255, 232, 126)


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


def _load_readable_font(image_font: object, pixel_size: int) -> object:
    """Use a scalable installed font when possible, with Pillow's fallback."""
    candidates = (
        "DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/segoeuib.ttf",
    )
    for candidate in candidates:
        try:
            return image_font.truetype(candidate, size=pixel_size)
        except (OSError, IOError):
            continue
    return image_font.load_default()


def _label_font_size(width: int, height: int, rows: int, cols: int) -> int:
    """Keep four-character headers legible without entering a source cell."""
    cell_width = width / cols
    cell_height = height / rows
    return max(12, min(24, round(min(cell_width * 0.34, cell_height * 0.44))))


def _text_size(draw: object, label: str, font: object) -> tuple[int, int]:
    left, top, right, bottom = draw.textbbox((0, 0), label, font=font)
    return right - left, bottom - top


def _draw_centered_text(draw: object, center: tuple[int, int], label: str, font: object) -> None:
    text_width, text_height = _text_size(draw, label, font)
    draw.text(
        (round(center[0] - text_width / 2), round(center[1] - text_height / 2)),
        label,
        fill=HEADER_TEXT,
        font=font,
    )


def draw_overlay(source: Path, output: Path, rows: int, cols: int) -> tuple[list[GridCell], list[str]]:
    """Render labels outside the source raster while returning source coordinates."""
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
    font = _load_readable_font(ImageFont, _label_font_size(width, height, rows, cols))
    measurement = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    row_label_width, _ = _text_size(measurement, f"R{rows:02d}", font)
    _, col_label_height = _text_size(measurement, f"C{cols:02d}", font)
    # Padding changes only display-space.  Every GridCell remains source-relative.
    left_gutter = max(row_label_width + 16, 40)
    top_gutter = max(col_label_height + 16, 32)
    overlay = Image.new("RGB", (width + left_gutter, height + top_gutter), GUTTER_BACKGROUND)
    overlay.paste(image, (left_gutter, top_gutter))
    draw = ImageDraw.Draw(overlay, "RGBA")

    # Draw each internal source boundary exactly once; headers never enter cells.
    for col in range(1, cols):
        x = left_gutter + round(col * width / cols)
        draw.line((x, top_gutter, x, top_gutter + height - 1), fill=GRID_LINE, width=1)
    for row in range(1, rows):
        y = top_gutter + round(row * height / rows)
        draw.line((left_gutter, y, left_gutter + width - 1, y), fill=GRID_LINE, width=1)

    for row in range(rows):
        _, top, _, cell_height = cells[row * cols].rect
        _draw_centered_text(
            draw,
            (left_gutter // 2, top_gutter + top + round(cell_height / 2)),
            f"R{row + 1:02d}",
            font,
        )
    for col in range(cols):
        left, _, cell_width, _ = cells[col].rect
        _draw_centered_text(
            draw,
            (left_gutter + left + round(cell_width / 2), top_gutter // 2),
            f"C{col + 1:02d}",
            font,
        )

    output.parent.mkdir(parents=True, exist_ok=True)
    overlay.save(output)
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
