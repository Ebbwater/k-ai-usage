#!/usr/bin/env python3
"""Build one distributable KAIUSAGE archive (+ sha256) from the current tree.

    make dist            # native target, detected from the build host
    python3 tools/make_dist.py [--version X.Y.Z] [--target TRIPLE] [--out DIR]

Targets are Rust-style triples mapped to the release labels the installers
understand:

    x86_64-unknown-linux-gnu    -> linux-x86_64
    aarch64-unknown-linux-gnu   -> linux-arm64
    x86_64-unknown-linux-musl   -> linux-x86_64-musl
    aarch64-unknown-linux-musl  -> linux-arm64-musl
    x86_64-apple-darwin         -> darwin-x86_64
    aarch64-apple-darwin        -> darwin-arm64
    x86_64-pc-windows-msvc      -> windows-x86_64

Windows archives are ZIP files containing ``bin/kaiusage.exe`` plus the
PowerShell installer; every other target is a .tar.gz. CI builds each target
on a native runner and hands the finished artifacts to ``make_dist`` via
``--binary PATH`` + ``--target TRIPLE`` so the label always matches the
binary that was actually built.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import platform
import re
import shutil
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION_RE = re.compile(r'version:\s*"([^"]+)"')

TARGET_LABELS = {
    "x86_64-unknown-linux-gnu": "linux-x86_64",
    "aarch64-unknown-linux-gnu": "linux-arm64",
    "x86_64-unknown-linux-musl": "linux-x86_64-musl",
    "aarch64-unknown-linux-musl": "linux-arm64-musl",
    "x86_64-apple-darwin": "darwin-x86_64",
    "aarch64-apple-darwin": "darwin-arm64",
    "x86_64-pc-windows-msvc": "windows-x86_64",
}

UNIX_FILES = [
    "install.sh",
    "kaiusage",
    "README.md",
    "Makefile",
    "workspace.blood",
]
WINDOWS_FILES = [
    "install.ps1",
    "kaiusage.cmd",
    "README.md",
    "Makefile",
    "workspace.blood",
]
RUNTIME_DIRS = [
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
EXECUTABLES = [
    "install.sh",
    "kaiusage",
    "scripts/live_snapshot.py",
    "scripts/local_aiusage.py",
    "scripts/fit_prices.py",
    "scripts/portable.py",
    "scripts/kaiusage-source",
    "scripts/install-source-host.sh",
    "integrations/herdr/ensure_pane.py",
    "integrations/herdr/ensure_hc_pane.py",
    "integrations/herdr/run-kaiusage.sh",
]


def detect_version(explicit: str) -> str:
    if explicit:
        return explicit
    text = (ROOT / "app" / "package.blood").read_text()
    m = VERSION_RE.search(text)
    return m.group(1) if m else "0.0.0"


def detect_target() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower()
    arch = {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "aarch64", "aarch64": "aarch64"}.get(machine, machine)
    if system == "linux":
        return f"{arch}-unknown-linux-gnu"
    if system == "darwin":
        return f"{arch}-apple-darwin"
    if system.startswith("win"):
        return f"{arch}-pc-windows-msvc"
    return f"{arch}-unknown-{system}"


def target_label(target: str) -> str:
    if target == "windows-x86_64":
        return "windows-x86_64"
    if target in TARGET_LABELS:
        return TARGET_LABELS[target]
    # Already a label (e.g. linux-arm64) or an unknown triple.
    if "-unknown-" in target or "-apple-" in target or "-pc-windows" in target:
        parts = target.split("-")
        arch = {"x86_64": "x86_64", "aarch64": "arm64"}.get(parts[0], parts[0])
        if "windows" in target:
            return f"windows-{arch}"
        if "apple" in target or "darwin" in target:
            return f"darwin-{arch}"
        if "linux" in target:
            suffix = "-musl" if "musl" in target else ""
            return f"linux-{arch}{suffix}"
    return target


def is_windows_label(label: str) -> bool:
    return label.startswith("windows-")


def binary_name(label: str) -> str:
    return "kaiusage.exe" if is_windows_label(label) else "kaiusage"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _copy_tree(src: Path, dst: Path) -> None:
    if src.is_dir():
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def stage_tree(stage: Path, binary: Path, label: str) -> None:
    windows = is_windows_label(label)
    for rel in (WINDOWS_FILES if windows else UNIX_FILES):
        src = ROOT / rel
        if src.exists():
            _copy_tree(src, stage / rel)
    for rel in RUNTIME_DIRS:
        src = ROOT / rel
        if src.exists():
            _copy_tree(src, stage / rel)
    bin_dir = stage / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(binary, bin_dir / binary_name(label))
    if not windows:
        for rel in EXECUTABLES + [f"bin/{binary_name(label)}"]:
            p = stage / rel
            if p.exists():
                p.chmod(0o755)


def write_tar(stage: Path, top: str, archive: Path) -> None:
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(stage, arcname=top)


def write_zip(stage: Path, top: str, archive: Path) -> None:
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(stage.rglob("*")):
            if path.is_file():
                zf.write(path, arcname=str(Path(top) / path.relative_to(stage)))


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--version", default="", help="override app/package.blood version")
    ap.add_argument("--target", default="", help="target triple or release label (default: detected)")
    ap.add_argument("--binary", default="", help="prebuilt binary to package (default: bin/kaiusage[.exe])")
    ap.add_argument("--out", type=Path, default=ROOT / "dist")
    args = ap.parse_args(argv)

    target = args.target.strip() or detect_target()
    label = target_label(target)
    version = detect_version(args.version)
    top = f"kaiusage-{version}-{label}"
    windows = is_windows_label(label)
    ext = ".zip" if windows else ".tar.gz"

    if args.binary:
        binary = Path(args.binary)
        if not binary.is_absolute():
            binary = (ROOT / binary)
    else:
        binary = ROOT / "bin" / binary_name(label)
    if not binary.exists():
        print(f"make_dist: binary missing at {binary} — run `make build` first", file=sys.stderr)
        return 2

    args.out.mkdir(parents=True, exist_ok=True)
    archive = args.out / f"{top}{ext}"

    with tempfile.TemporaryDirectory(prefix="kaiusage-dist-") as tmp:
        stage = Path(tmp) / top
        stage.mkdir()
        stage_tree(stage, binary, label)
        if windows:
            write_zip(stage, top, archive)
        else:
            write_tar(stage, top, archive)
    digest = sha256_file(archive)
    (args.out / f"{archive.name}.sha256").write_text(f"{digest}  {archive.name}\n")
    print(f"wrote {archive} ({archive.stat().st_size:,} bytes) target={label}")
    print(f"sha256 {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
