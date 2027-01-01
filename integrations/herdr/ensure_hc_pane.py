#!/usr/bin/env python3
"""Ensure a persistent `hc` (herdr-core) terminal named `kaiusage` exists.

    python3 ensure_hc_pane.py              ensure it is running in the background
    python3 ensure_hc_pane.py --attach     ensure it, then attach this terminal
    python3 ensure_hc_pane.py --check      report only; exit 1 when not running
    python3 ensure_hc_pane.py --dry-run    print the plan; change nothing

The terminal runs integrations/herdr/run-kaiusage.sh (restart loop) with
`hc run --bg --no-parent --outlive-parent --keep`, so it survives the caller
and can be reattached from any terminal with `hc attach kaiusage`.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HC = os.environ.get("HC_BIN_PATH", "").strip() or shutil.which("hc") or ""
NAME = os.environ.get("KAIUSAGE_HC_NAME", "").strip() or "kaiusage"


def install_root() -> Path:
    override = os.environ.get("KAIUSAGE_HOME", "").strip()
    if override:
        return Path(override).expanduser()
    return Path(__file__).resolve().parents[2]


def _run(args: list[str], timeout: float = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run([HC, *args], capture_output=True, text=True, timeout=timeout)


def _json(args: list[str]) -> dict:
    done = _run(args)
    if done.returncode != 0:
        raise RuntimeError(f"hc {' '.join(args)} -> exit {done.returncode}: {done.stderr.strip()[:200]}")
    out = done.stdout.strip()
    return json.loads(out) if out.startswith("{") else {}


def _terminals() -> list[dict]:
    data = _json(["ls", "--all", "--json"])
    terms = data.get("terminals")
    return terms if isinstance(terms, list) else []


def _find_named() -> dict | None:
    for term in _terminals():
        if term.get("name") == NAME:
            return term
    return None


def _wait_for_paint(timeout: float) -> bool:
    end = time.time() + max(0.5, timeout)
    while time.time() < end:
        try:
            done = _run(["read", NAME], timeout=5)
            text = done.stdout or ""
            if done.returncode == 0 and ("KAIUSAGE" in text or "USAGE PULSE" in text):
                return True
        except Exception:
            pass
        time.sleep(0.3)
    return False


def ensure(args: argparse.Namespace) -> tuple[str, int]:
    if not HC:
        return "hc command not found (install herdr-core/hc or set HC_BIN_PATH)", 1
    root = install_root()
    launcher = root / "integrations" / "herdr" / "run-kaiusage.sh"
    if not launcher.exists():
        launcher = root / "kaiusage"
    existing = _find_named()
    live = existing if existing and existing.get("state") == "live" else None
    if live:
        address = live.get("address") or live.get("name") or NAME
        return f"running  {NAME} -> {address}  (attach: hc attach {NAME})", 0
    if args.check:
        if existing:
            return f"not running  {NAME} exists in state={existing.get('state')}  (run without --check)", 1
        return f"missing  {NAME}  (run without --check to start it)", 1
    run_args = ["run", "--json", "--name", NAME, "--bg", "--cwd", str(root),
                "--no-parent", "--outlive-parent", "--keep", str(launcher)]
    if args.dry_run:
        return "would ensure: " + " ".join([HC, *run_args]), 0
    if existing:
        try:
            _run(["rm", NAME])
        except Exception:
            pass
    done = _run(run_args)
    if done.returncode != 0:
        return f"hc run failed ({done.returncode}): {done.stderr.strip()[:200]}", 1
    address = ""
    out = done.stdout.strip()
    try:
        address = str((json.loads(out) if out.startswith("{") else {}).get("address") or "")
    except Exception:
        pass
    painted = _wait_for_paint(args.timeout)
    label = f"{NAME} -> {address}" if address else NAME
    return f"started  {label}  (paint {'ok' if painted else 'pending'}; attach: hc attach {NAME})", 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--attach", action="store_true", help="attach this terminal after ensuring it is running")
    ap.add_argument("--check", action="store_true", help="report only; exit 1 when not running")
    ap.add_argument("--dry-run", action="store_true", help="print the plan; change nothing")
    ap.add_argument("--timeout", type=float, default=15.0, help="seconds to wait for the first dashboard paint")
    ap.add_argument("--verbose", "-v", action="store_true")
    args = ap.parse_args(argv)
    try:
        line, rc = ensure(args)
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"kaiusage/hc: {exc}", file=sys.stderr)
        return 1
    print(f"kaiusage/hc: {line}")
    if rc != 0:
        return rc
    if args.attach and not args.dry_run:
        if not HC:
            print("kaiusage/hc: hc command not found", file=sys.stderr)
            return 1
        try:
            return subprocess.run([HC, "attach", NAME]).returncode
        except Exception as exc:
            print(f"kaiusage/hc: attach failed: {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
