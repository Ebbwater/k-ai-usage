#!/usr/bin/env python3
"""Assemble docs/demo.gif from the README screenshots (no VHS/ffmpeg needed).

    python3 tools/make_gif.py [out.gif] [seconds-per-frame]
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
FRAMES = ["overview", "models", "quotas", "agents", "help"]


def main(argv: list[str]) -> int:
    out = Path(argv[1]) if len(argv) > 1 else ROOT / "docs" / "demo.gif"
    per_frame = float(argv[2]) if len(argv) > 2 else 1.4
    images = []
    size = None
    for name in FRAMES:
        path = ROOT / "docs" / "screenshots" / f"{name}.png"
        if not path.exists():
            print(f"make_gif: missing {path} (run make screenshots)", file=sys.stderr)
            return 2
        im = Image.open(path).convert("RGB")
        if size is None:
            size = im.size
        elif im.size != size:
            im = im.resize(size)
        images.append(im)
    out.parent.mkdir(parents=True, exist_ok=True)
    images[0].save(out, save_all=True, append_images=images[1:], duration=int(per_frame * 1000), loop=0, optimize=True)
    print(f"wrote {out} ({len(images)} frames @ {per_frame}s, {out.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
