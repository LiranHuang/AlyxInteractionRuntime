"""Focused geometry and raster tests for the source-coordinate grid overlay."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest


OVERLAY_PATH = Path(__file__).with_name("steam_wotb_grid_overlay.py")
SPEC = importlib.util.spec_from_file_location("steam_wotb_grid_overlay_test", OVERLAY_PATH)
assert SPEC and SPEC.loader
grid = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = grid
SPEC.loader.exec_module(grid)


def _require_pillow():
    return pytest.importorskip("PIL.Image")


def _write_pattern(path: Path, width: int, height: int):
    image_module = _require_pillow()
    image = image_module.new("RGB", (width, height))
    image.putdata([
        ((x * 17 + y * 3) % 256, (x * 7 + y * 19) % 256, (x * 11 + y * 13) % 256)
        for y in range(height)
        for x in range(width)
    ])
    image.save(path)
    return image


def test_build_cells_and_quarter_centers_remain_source_relative() -> None:
    cells = grid.build_cells(width=2048, height=1536, rows=16, cols=24)

    assert len(cells) == 384
    assert cells[0].id == "R01C01"
    assert cells[0].rect == [0, 0, 85, 96]
    assert cells[0].center == [42, 48]
    assert cells[-1].id == "R16C24"
    assert cells[-1].rect == [1963, 1440, 85, 96]
    assert cells[-1].center == [2006, 1488]
    # The four click quarters are calculated from the unchanged source rect.
    left, top, width, height = cells[-1].rect
    assert [left + width // 4, top + height // 4] == [1984, 1464]
    assert [left + (3 * width) // 4, top + (3 * height) // 4] == [2026, 1512]


def test_overlay_adds_gutters_without_changing_non_boundary_source_pixels(tmp_path: Path) -> None:
    image_module = _require_pillow()
    source_path = tmp_path / "source.png"
    output_path = tmp_path / "overlay.png"
    source = _write_pattern(source_path, width=240, height=160)

    cells, blockers = grid.draw_overlay(source_path, output_path, rows=4, cols=6)
    overlay = image_module.open(output_path).convert("RGB")
    left_gutter = overlay.width - source.width
    top_gutter = overlay.height - source.height

    assert blockers == []
    assert cells == grid.build_cells(240, 160, 4, 6)
    assert left_gutter >= 40
    assert top_gutter >= 32
    assert overlay.size == (source.width + left_gutter, source.height + top_gutter)
    assert overlay.getpixel((left_gutter + 11, top_gutter + 11)) == source.getpixel((11, 11))

    vertical_boundaries = {round(col * source.width / 6) for col in range(1, 6)}
    horizontal_boundaries = {round(row * source.height / 4) for row in range(1, 4)}
    for y in range(source.height):
        for x in range(source.width):
            if x in vertical_boundaries or y in horizontal_boundaries:
                continue
            # Header glyphs are outside the source offset; there is no text in a cell.
            assert overlay.getpixel((left_gutter + x, top_gutter + y)) == source.getpixel((x, y))


def test_overlay_keeps_source_edge_cells_at_original_coordinates(tmp_path: Path) -> None:
    image_module = _require_pillow()
    source_path = tmp_path / "edge-source.png"
    output_path = tmp_path / "edge-overlay.png"
    source = _write_pattern(source_path, width=2048, height=1536)

    cells, blockers = grid.draw_overlay(source_path, output_path, rows=16, cols=24)
    overlay = image_module.open(output_path).convert("RGB")
    left_gutter = overlay.width - source.width
    top_gutter = overlay.height - source.height

    assert blockers == []
    assert cells[-1].rect == [1963, 1440, 85, 96]
    assert cells[-1].center == [2006, 1488]
    assert overlay.getpixel((left_gutter + 2047, top_gutter + 1535)) == source.getpixel((2047, 1535))
