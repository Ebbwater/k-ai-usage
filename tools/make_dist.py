#!/usr/bin/env python3
"""Build a distributable KAIUSAGE tarball (+ sha256) from the current tree.

    make dist            # or: python3 tools/make_dist.py [--version X.Y.Z] [--out DIR]

The tarball is a complete release tree: prebuilt binary, launcher, helper
scripts, bundled data, connection docs, Herdr/hc integration, and the full
UI + tracker source (`app/`, `scripts/`, `vendor/batatui/`, tools, tests,
reference). `install.sh` inside it does the runtime install; rebuilding from
source still uses `make build`.
"""
from __future__ import annotations

import argparse
import hashlib
import platform
import re
import shutil
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION_RE = re.compile(r'version:\s*"([^"]+)"')

RUNTIME_FILES = [
    "install.sh",
    "kaiusage",
    "README.md",
    "Makefile",
    "workspace.blood",
]
RUNTIME_DIRS = [
    "bin",
    "scripts",
    "config",
    "data",
    "docs",
    "integrations",
    "app",
    "tools",
    "tests",
    "reference",
    "vendor/batatui",
]


def detect_version(explicit: str) -> str:
    if explicit:
        return explicit
    text = (ROOT / "app" / "package.blood").read_text()
    m = VERSION_RE.search(text)
    return m.group(1) if m else "0.0.0"


def machine_label() -> str:
    system = platform.system().lower() or "unknown"
    machine = platform.machine().lower() or "unknown"
    machine = {"x86_64": "x86_64", "amd64": "x86_64"}.get(machine, machine)
    return f"{system}-{machine}"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--version", default="", help="override app/package.blood version")
    ap.add_argument("--out", type=Path, default=ROOT / "dist")
    args = ap.parse_args(argv)
    binary = ROOT / "bin" / "kaiusage"
    if not binary.exists():
        print("make_dist: bin/kaiusage missing — run `make build` first", file=sys.stderr)
        return 2
    version = detect_version(args.version)
    label = machine_label()
    top = f"kaiusage-{version}-{label}"
    args.out.mkdir(parents=True, exist_ok=True)
    archive = args.out / f"{top}.tar.gz"

    with tempfile.TemporaryDirectory(prefix="kaiusage-dist-") as tmp:
        stage = Path(tmp) / top
        stage.mkdir()
        for rel in RUNTIME_FILES:
            src = ROOT / rel
            if src.exists():
                shutil.copy2(src, stage / rel)
        for rel in RUNTIME_DIRS:
            src = ROOT / rel
            if not src.exists():
                continue
            dst = stage / rel
            if src.is_dir():
                shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
        # An executable bit sometimes gets lost in copytree on odd filesystems.
        for rel in ("install.sh", "kaiusage", "scripts/live_snapshot.py", "scripts/local_aiusage.py",
                    "scripts/kaiusage-source", "scripts/install-source-host.sh",
                    "integrations/herdr/ensure_pane.py", "integrations/herdr/ensure_hc_pane.py",
                    "integrations/herdr/run-kaiusage.sh", "bin/kaiusage"):
            p = stage / rel
            if p.exists():
                p.chmod(0o755)
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(stage, arcname=top)
    digest = sha256_file(archive)
    (args.out / f"{top}.tar.gz.sha256").write_text(f"{digest}  {archive.name}\n")
    print(f"wrote {archive} ({archive.stat().st_size:,} bytes)")
    print(f"sha256 {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
