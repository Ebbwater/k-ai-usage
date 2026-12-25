#!/usr/bin/env python3
"""Render a `kaiusage --cells` frame to a colored PNG for visual review.

    ./kaiusage --cells --width 160 --height 44 | python3 tools/render_png.py out.png 160 44

Cells are TSV records (symbol, fg, bg, modifier bits, underline) in row-major
order. The renderer is intentionally simple: DejaVu Sans Mono, true-color cell
backgrounds, bold/dim/underline support.
"""
from __future__ import annotations

import argparse
import re
import sys
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT_REGULAR = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"
FONT_ITALIC = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Oblique.ttf"
DEFAULT_FG = (0xE8, 0xEF, 0xF9)
DEFAULT_BG = (0x06, 0x0A, 0x11)
ANSI = {
    "Black": (0x1D, 0x1F, 0x21), "Red": (0xE0, 0x5C, 0x5C), "Green": (0x4E, 0xC9, 0x7A),
    "Yellow": (0xD9, 0xB8, 0x4A), "Blue": (0x5B, 0x8F, 0xE0), "Magenta": (0xC6, 0x78, 0xDD),
    "Cyan": (0x56, 0xB6, 0xC2), "Gray": (0xA0, 0xA8, 0xB4), "DarkGray": (0x5C, 0x66, 0x74),
    "LightRed": (0xFF, 0x7A, 0x7A), "LightGreen": (0x7E, 0xE0, 0x9A), "LightYellow": (0xF5, 0xD4, 0x67),
    "LightBlue": (0x82, 0xB4, 0xFF), "LightMagenta": (0xE0, 0x9C, 0xF5), "LightCyan": (0x7F, 0xDB, 0xE6),
    "White": (0xF2, 0xF5, 0xFA),
}


@lru_cache(maxsize=None)
def xterm(i: int) -> tuple[int, int, int]:
    if i < 16:
        names = ["Black", "Red", "Green", "Yellow", "Blue", "Magenta", "Cyan", "Gray", "DarkGray",
                 "LightRed", "LightGreen", "LightYellow", "LightBlue", "LightMagenta", "LightCyan", "White"]
        return ANSI.get(names[i], DEFAULT_FG)
    if i < 232:
        i -= 16
        r, g, b = i // 36, (i // 6) % 6, i % 6
        conv = lambda v: 0 if v == 0 else 55 + v * 40
        return (conv(r), conv(g), conv(b))
    v = 8 + (i - 232) * 10
    return (v, v, v)


def parse_color(text: str, fallback):
    text = text.strip()
    if not text or text in {"Inherit", "Reset"}:
        return None
    m = re.fullmatch(r"Rgb\((\d+),\s*(\d+),\s*(\d+)\)", text)
    if m:
        return tuple(int(x) for x in m.groups())
    m = re.fullmatch(r"Indexed\((\d+)\)", text)
    if m:
        return xterm(int(m.group(1)))
    if text in ANSI:
        return ANSI[text]
    return fallback


def clip_color(c, bg, amount: float):
    return tuple(int(round(v * (1.0 - amount) + b * amount)) for v, b in zip(c, bg))


@lru_cache(maxsize=None)
def font(kind: str, size: int):
    path = {"regular": FONT_REGULAR, "bold": FONT_BOLD, "italic": FONT_ITALIC}.get(kind, FONT_REGULAR)
    return ImageFont.truetype(path, size)


def render(rows: list[list[tuple[str, str, str, int, str]]], cols: int, out: Path, cw: int, ch: int, size: int, pad: int) -> None:
    width, height = cols * cw + pad * 2, len(rows) * ch + pad * 2
    img = Image.new("RGB", (width, height), DEFAULT_BG)
    draw = ImageDraw.Draw(img)
    f_reg, f_bold, f_it = font("regular", size), font("bold", size), font("italic", size)
    # Baselines tuned to DejaVu Sans Mono: center glyph box vertically in the cell.
    ascent, descent = f_reg.getmetrics()
    y_off = (ch - (ascent + descent)) // 2 + 1
    for r, row in enumerate(rows):
        for c, (sym, fg_s, bg_s, add, _ul) in enumerate(row[:cols]):
            x, y = pad + c * cw, pad + r * ch
            fg = parse_color(fg_s, DEFAULT_FG) or DEFAULT_FG
            bg = parse_color(bg_s, DEFAULT_BG) or DEFAULT_BG
            if add & 2:  # DIM
                fg = clip_color(fg, bg, 0.44)
            draw.rectangle([x, y, x + cw - 1, y + ch - 1], fill=bg)
            if sym.strip():
                bold = bool(add & 1)
                italic = bool(add & 4)
                f = f_bold if bold else (f_it if italic else f_reg)
                draw.text((x, y + y_off), sym, font=f, fill=fg)
                if bold and not italic and sym not in {"█", "░", "▁", "▂", "▃", "▄", "▅", "▆", "▇", "▌", "┄"}:
                    # DejaVu Mono Bold is already strong; add a fractional second pass
                    # only on plain text to approximate a terminal's bright bold.
                    pass
            if add & 8:  # UNDERLINED
                draw.line([(x, y + ch - 3), (x + cw - 1, y + ch - 3)], fill=fg)
            if add & 256:  # CROSSED_OUT
                draw.line([(x, y + ch // 2), (x + cw - 1, y + ch // 2)], fill=fg)
    img.save(out)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("output", type=Path)
    ap.add_argument("--cols", type=int, default=160)
    ap.add_argument("--rows", type=int, default=44)
    ap.add_argument("--cell-w", type=int, default=11)
    ap.add_argument("--cell-h", type=int, default=24)
    ap.add_argument("--font-size", type=int, default=18)
    ap.add_argument("--pad", type=int, default=18)
    ap.add_argument("input", nargs="?", default="-")
    args = ap.parse_args(argv)
    text = sys.stdin.read() if args.input == "-" else Path(args.input).read_text()
    cells = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) < 5:
            continue
        sym, fg, bg, add, ul = parts[:5]
        try:
            bits = int(add)
        except ValueError:
            bits = 0
        cells.append((sym, fg, bg, bits, ul))
    rows = [cells[i:i + args.cols] for i in range(0, len(cells), args.cols)]
    rows = rows[:args.rows]
    rows += [[(" ", "Inherit", "Inherit", 0, "Inherit")] * args.cols for _ in range(args.rows - len(rows))]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    render(rows, args.cols, args.output, args.cell_w, args.cell_h, args.font_size, args.pad)
    print(f"wrote {args.output} ({args.cols}x{args.rows})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
