#!/usr/bin/env python3
"""Idempotently pin KAIUSAGE in its own Herdr workspace.

Creates the workspace only when no workspace carries the label, reuses its
first pane otherwise, and types the launcher into that pane only when the
foreground process is a plain shell. If KAIUSAGE is already in front, it
reports `running` instead of starting a second copy.

    python3 ensure_pane.py              pin (no focus change)
    python3 ensure_pane.py --focus      pin and focus the workspace
    python3 ensure_pane.py --check      report only; exit 1 when not pinned
    python3 ensure_pane.py --dry-run    print the plan; change nothing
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

HERDR = os.environ.get("HERDR_BIN_PATH") or shutil.which("herdr") or "herdr"
LABEL = os.environ.get("KAIUSAGE_HERDR_LABEL", "KAIUSAGE")
PANE_LABEL = "KAIUSAGE · k-server AI usage"
SHELLS = {"bash", "sh", "dash", "zsh", "fish", "ksh"}
MARKERS = ("kaiusage", "live_snapshot.py", "run-kaiusage.sh")


def install_root() -> Path:
    override = os.environ.get("KAIUSAGE_HOME", "").strip()
    if override:
        return Path(override).expanduser()
    # integrations/herdr/ensure_pane.py -> repo/install root
    return Path(__file__).resolve().parents[2]


def call(*args: str, timeout: int = 30) -> dict:
    proc = subprocess.run([HERDR, *args], capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"herdr {' '.join(args)} -> exit {proc.returncode}: {proc.stderr.strip()[:240]}")
    out = proc.stdout.strip()
    return json.loads(out) if out.startswith("{") else {}


def list_workspaces() -> list[dict]:
    return call("workspace", "list").get("result", {}).get("workspaces", [])


def list_panes() -> list[dict]:
    return call("pane", "list").get("result", {}).get("panes", [])


def foreground(pane_id: str) -> list[dict]:
    info = call("pane", "process-info", "--pane", pane_id).get("result", {}).get("process_info", {})
    out: list[dict] = []
    for proc in info.get("foreground_processes") or []:
        argv = proc.get("argv") or []
        if argv:
            out.append({"name": os.path.basename(str(argv[0])), "argv": [str(p) for p in argv]})
    return out


def is_ours(procs: list[dict]) -> bool:
    for proc in procs:
        joined = " ".join(proc["argv"])
        if proc["name"] == "kaiusage" or "run-kaiusage.sh" in joined or "live_snapshot.py" in joined:
            return True
        if any(marker in joined for marker in MARKERS):
            return True
    return False


def ensure(args: argparse.Namespace) -> str:
    root = install_root()
    launcher = root / "integrations" / "herdr" / "run-kaiusage.sh"
    if not launcher.exists():
        launcher = root / "kaiusage"
    workspaces = list_workspaces()
    match = next((w for w in workspaces if w.get("label") == LABEL), None)

    if match is None:
        if args.check:
            return f"missing workspace {LABEL!r} (run without --check to create it)"
        if args.dry_run:
            return f"would create workspace {LABEL!r} at {root} and start {launcher}"
        created = call("workspace", "create", "--label", LABEL, "--cwd", str(root), "--no-focus")
        pane = created.get("result", {}).get("root_pane", {})
        pane_id = pane.get("pane_id")
        if not pane_id:
            raise RuntimeError("workspace create returned no root pane")
        time.sleep(1.5)
        status = f"created workspace {LABEL!r} -> {pane_id}"
        tab_id = pane.get("tab_id", "")
        workspace_id = created.get("result", {}).get("workspace", {}).get("workspace_id", "")
    else:
        panes = [p for p in list_panes() if p.get("workspace_id") == match["workspace_id"]]
        if not panes:
            raise RuntimeError(f"workspace {LABEL!r} exists with no panes")
        pane = sorted(panes, key=lambda p: p["pane_id"])[0]
        pane_id = pane["pane_id"]
        tab_id = pane.get("tab_id", "")
        status = f"reused workspace {LABEL!r} -> {pane_id}"
        workspace_id = match["workspace_id"]

    if args.dry_run:
        return f"{status}; would ensure pane label {PANE_LABEL!r} and launcher {launcher}"

    def rename() -> None:
        try:
            call("pane", "rename", pane_id, PANE_LABEL)
        except Exception:
            pass
        if tab_id:
            try:
                call("tab", "rename", tab_id, LABEL)
            except Exception:
                pass

    procs = foreground(pane_id)
    if is_ours(procs):
        rename()
        if args.focus and workspace_id:
            call("workspace", "focus", workspace_id)
        return f"running  {status} (KAIUSAGE already in front)"
    if args.check:
        return f"not running  {status}: foreground is {[p['name'] for p in procs] or 'empty'}"
    busy = [p["name"] for p in procs if p["name"] not in SHELLS]
    if busy:
        return f"skipped  {status}: foreground is {', '.join(busy)}, not a shell and not KAIUSAGE"

    call("pane", "run", pane_id, str(launcher))
    rename()
    try:
        call(
            "pane", "wait-output", pane_id,
            "--match", "USAGE PULSE", "--source", "visible",
            "--timeout", str(args.timeout * 1000),
            timeout=args.timeout + 10,
        )
    except Exception:
        pass  # the check below still reports honestly from a fresh read
    procs = foreground(pane_id)
    if args.focus and workspace_id:
        call("workspace", "focus", workspace_id)
    if is_ours(procs):
        return f"started  {status} <- {launcher.name}"
    return f"launched  {status} <- {launcher.name} (not yet foreground; inspect the pane)"


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true", help="report only; exit 1 when not pinned/running")
    ap.add_argument("--dry-run", action="store_true", help="print the plan and change nothing")
    ap.add_argument("--focus", action="store_true", help="focus the KAIUSAGE workspace")
    ap.add_argument("--verbose", "-v", action="store_true")
    ap.add_argument("--timeout", type=int, default=20, help="seconds to wait for the dashboard to paint")
    args = ap.parse_args(argv)
    try:
        line = ensure(args)
    except (RuntimeError, json.JSONDecodeError, subprocess.SubprocessError) as exc:
        print(f"kaiusage/herdr: {exc}", file=sys.stderr)
        return 1
    print(f"kaiusage/herdr: {line}")
    if args.check and not (line.startswith("running") or line.startswith("started")):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
