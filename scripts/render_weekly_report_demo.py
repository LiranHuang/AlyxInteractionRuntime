#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import textwrap
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ROOT = ROOT / "alyx_interaction_runtime/assets/weekly_report_plugin"
DEFAULT_FONT = Path("/mnt/c/Windows/Fonts/msyh.ttc")
BOLD_FONT = Path("/mnt/c/Windows/Fonts/msyhbd.ttc")


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    candidates = [BOLD_FONT if bold else DEFAULT_FONT, DEFAULT_FONT, Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")]
    for path in candidates:
        if path.exists():
            return ImageFont.truetype(str(path), size=size)
    return ImageFont.load_default()


def _load_content(path: Path) -> dict[str, Any]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, dict) and isinstance(raw.get("reply"), str):
        try:
            nested = json.loads(raw["reply"])
            if isinstance(nested, dict):
                return nested
        except Exception:
            pass
    return raw if isinstance(raw, dict) else {}


def _wrap(text: Any, width: int) -> list[str]:
    value = str(text or "").replace("\n", " ").strip()
    if not value:
        return []
    lines: list[str] = []
    for part in textwrap.wrap(value, width=width, break_long_words=False, replace_whitespace=False):
        lines.append(part)
    return lines or [value]


def _box(draw: ImageDraw.ImageDraw, xy: tuple[int, int, int, int], fill: str, outline: str = "#d9e0e7") -> None:
    draw.rounded_rectangle(xy, radius=16, fill=fill, outline=outline, width=2)


def _section(draw: ImageDraw.ImageDraw, y: int, title: str) -> int:
    draw.rounded_rectangle((54, y, 1026, y + 54), radius=12, fill="#2f6f73")
    draw.text((84, y + 11), title, fill="white", font=_font(27, True))
    return y + 78


def _paste_alyx(canvas: Image.Image, path: Path, x: int, y: int, w: int, h: int) -> None:
    if not path.exists():
        return
    img = Image.open(path).convert("RGBA")
    img.thumbnail((w, h), Image.Resampling.LANCZOS)
    canvas.alpha_composite(img, (x + (w - img.width) // 2, y + h - img.height))


def render(content_path: Path, output_path: Path, alyx_image: Path) -> Path:
    data = _load_content(content_path)
    topics = list(data.get("topics") or [])
    portraits = list(data.get("member_portraits") or [])
    quotes = list(data.get("high_energy_quotes") or [])
    subgroups = list(data.get("subgroups") or [])
    stats = list(data.get("stats") or [])
    commentary = data.get("alyx_commentary") if isinstance(data.get("alyx_commentary"), dict) else {}

    width = 1080
    y = 56
    blocks_height = 430
    blocks_height += 110 + max(1, len(stats)) * 86
    blocks_height += 120 + max(1, len(subgroups)) * 74
    blocks_height += 120 + sum(92 + 28 * len(_wrap(t.get("summary", ""), 34)) for t in topics)
    blocks_height += 130 + ((len(portraits) + 1) // 2) * 190
    blocks_height += 130 + sum(76 + 24 * len(_wrap(q.get("text", ""), 34)) for q in quotes)
    blocks_height += 250
    height = max(1700, blocks_height)

    canvas = Image.new("RGBA", (width, height), "#f7f2e8")
    draw = ImageDraw.Draw(canvas)
    for i in range(0, height, 38):
        draw.line((0, i, width, i), fill="#efe4d3", width=1)
    draw.rectangle((0, 0, width, 34), fill="#f2a766")
    draw.rectangle((0, height - 34, width, height), fill="#74b7a5")

    title = str(data.get("title") or "军团周报")
    draw.text((54, y), title, fill="#22323a", font=_font(48, True))
    y += 70
    for line in _wrap(data.get("summary", ""), 20)[:5]:
        draw.text((58, y), line, fill="#526066", font=_font(24))
        y += 34
    _paste_alyx(canvas, alyx_image, 720, 72, 280, 360)
    y = max(y + 34, 430)

    y = _section(draw, y, "数据概览")
    for item in stats[:6]:
        _box(draw, (66, y, 1014, y + 68), "#ffffff")
        draw.text((94, y + 16), str(item.get("label") or ""), fill="#4b5961", font=_font(23, True))
        draw.text((780, y + 13), str(item.get("value") or ""), fill="#d85f4d", font=_font(28, True))
        y += 86
    y += 18

    y = _section(draw, y, "分团进度")
    for item in subgroups:
        name = str(item.get("name") or "")
        completed = int(item.get("completed_rewards") or 0)
        total = max(1, int(item.get("total_rewards") or 10))
        _box(draw, (66, y, 1014, y + 58), "#fffdf8")
        draw.text((92, y + 13), name, fill="#26343b", font=_font(23, True))
        bar_x, bar_y, bar_w = 238, y + 20, 560
        draw.rounded_rectangle((bar_x, bar_y, bar_x + bar_w, bar_y + 18), radius=9, fill="#e6edf0")
        draw.rounded_rectangle((bar_x, bar_y, bar_x + int(bar_w * completed / total), bar_y + 18), radius=9, fill="#79b86e")
        draw.text((836, y + 12), str(item.get("progress") or f"{completed}/{total}"), fill="#2f6f73", font=_font(24, True))
        y += 74
    y += 20

    y = _section(draw, y, "本周话题")
    for idx, item in enumerate(topics, 1):
        lines = _wrap(item.get("summary", ""), 34)
        h = 88 + 28 * len(lines)
        _box(draw, (66, y, 1014, y + h), "#ffffff")
        draw.text((94, y + 18), f"{idx}. {item.get('title') or ''}", fill="#26343b", font=_font(25, True))
        ty = y + 56
        for line in lines:
            draw.text((112, ty), line, fill="#526066", font=_font(21))
            ty += 28
        tags = "  ".join(str(x) for x in list(item.get("tags") or [])[:3])
        if tags:
            draw.text((112, y + h - 32), tags, fill="#d85f4d", font=_font(18))
        y += h + 18
    y += 20

    y = _section(draw, y, "群友画像")
    x_positions = [66, 552]
    row_h = 190
    for i, item in enumerate(portraits):
        x = x_positions[i % 2]
        yy = y + (i // 2) * row_h
        _box(draw, (x, yy, x + 462, yy + 166), "#fffdf8")
        draw.text((x + 24, yy + 18), str(item.get("name") or "群友"), fill="#26343b", font=_font(24, True))
        draw.text((x + 24, yy + 52), " / ".join(str(t) for t in list(item.get("tags") or [])[:2]), fill="#2f6f73", font=_font(18, True))
        ty = yy + 82
        for line in _wrap(item.get("summary", ""), 20)[:3]:
            draw.text((x + 24, ty), line, fill="#526066", font=_font(19))
            ty += 25
    y += max(1, (len(portraits) + 1) // 2) * row_h + 18

    y = _section(draw, y, "高能发言")
    for item in quotes:
        lines = _wrap(item.get("text", ""), 34)
        h = 70 + 26 * len(lines)
        _box(draw, (66, y, 1014, y + h), "#ffffff")
        draw.text((94, y + 16), f"{item.get('speaker') or '群友'} · {item.get('date') or ''}", fill="#2f6f73", font=_font(20, True))
        ty = y + 46
        for line in lines:
            draw.text((112, ty), line, fill="#26343b", font=_font(20))
            ty += 26
        y += h + 16
    y += 20

    y = _section(draw, y, "Alyx 点评")
    _box(draw, (66, y, 1014, y + 176), "#fffdf8")
    draw.text((94, y + 18), str(commentary.get("title") or "Alyx点评"), fill="#26343b", font=_font(25, True))
    ty = y + 58
    for line in _wrap(commentary.get("text", ""), 38)[:4]:
        draw.text((112, ty), line, fill="#526066", font=_font(21))
        ty += 30

    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.convert("RGB").save(output_path, quality=93)
    return output_path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--content", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--alyx-image", default="/home/leon/OpenClawWorkspaces/QQManagerAgent/avatars/Alyx.png", type=Path)
    args = parser.parse_args()
    out = render(args.content, args.output, args.alyx_image)
    print(json.dumps({"ok": True, "output": str(out.resolve())}, ensure_ascii=False))


if __name__ == "__main__":
    main()
