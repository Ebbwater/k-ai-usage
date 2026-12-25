#!/usr/bin/env python3
"""Regenerate the README screenshots from the built dashboard.

    python3 tools/screenshots.py

Writes docs/screenshots/{overview,models,quotas,agents,help,compact}.png using
the dashboard's own --cells renderer (the same TSV the tests inspect).
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "screenshots"
BIN = ROOT / "kaiusage"
RENDER = ROOT / "tools" / "render_png.py"


def shot(name: str, args: list[str], cols: int, rows: int, cell_w: int, cell_h: int, font_size: int, pad: int) -> None:
    dump = subprocess.run([str(BIN), "--cells", *args], capture_output=True, text=True, check=True, cwd=ROOT).stdout
    target = OUT / f"{name}.png"
    subprocess.run(
        [sys.executable, str(RENDER), str(target), "--cols", str(cols), "--rows", str(rows),
         "--cell-w", str(cell_w), "--cell-h", str(cell_h), "--font-size", str(font_size), "--pad", str(pad), "-"],
        input=dump, text=True, check=True, cwd=ROOT,
    )


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    wide = dict(cols=160, rows=44, cell_w=11, cell_h=24, font_size=18, pad=18)
    shot("overview", ["--width", "160", "--height", "44", "--tab", "overview"], **wide)
    shot("models", ["--width", "160", "--height", "44", "--tab", "models"], **wide)
    shot("quotas", ["--width", "160", "--height", "44", "--tab", "quotas"], **wide)
    shot("agents", ["--width", "160", "--height", "44", "--tab", "agents"], **wide)
    shot("help", ["--width", "160", "--height", "44", "--keys", "?"], **wide)
    shot("compact", ["--width", "100", "--height", "30", "--tab", "overview"], cols=100, rows=30, cell_w=11, cell_h=24, font_size=18, pad=18)
    shot("quotas-compact", ["--width", "100", "--height", "30", "--tab", "quotas"], cols=100, rows=30, cell_w=11, cell_h=24, font_size=18, pad=18)
    print(f"screenshots written to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
