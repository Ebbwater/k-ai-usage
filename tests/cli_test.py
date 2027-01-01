#!/usr/bin/env python3
"""Black-box checks for the built binary: CLI contract, headless frames, cells, key scripting."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "kaiusage"
FAILS: list[str] = []


def run(*args: str, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(BIN), *args], cwd=ROOT, capture_output=True, text=True, timeout=timeout)


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        FAILS.append(label)


def frame(args: list[str], cols: int, rows: int) -> list[str]:
    done = run("--plain", "--width", str(cols), "--height", str(rows), *args)
    check(f"frame exits 0: {' '.join(args)} @ {cols}x{rows}", done.returncode == 0, done.stderr[:120])
    check(f"frame stderr empty: {' '.join(args)}", not done.stderr.strip(), done.stderr[:120])
    lines = done.stdout.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    check(f"frame has {rows} rows: {' '.join(args)} @ {cols}x{rows}", len(lines) == rows, f"got {len(lines)}")
    bad = [i for i, line in enumerate(lines) if len(line) != cols]
    check(f"frame is {cols} columns wide: {' '.join(args)}", not bad, f"rows {bad[:4]} widths {[len(lines[i]) for i in bad[:4]]}")
    return lines


def main() -> int:
    # CLI contract.
    help_done = run("--help")
    check("--help exits 0", help_done.returncode == 0)
    check("--help documents keys and periods", all(word in help_done.stdout for word in ("KAIUSAGE", "--period", "R refresh", "LIVE DATA", "--history", "1-5 views")))
    hist_done = run("--history")
    check("--history exits 0", hist_done.returncode == 0, hist_done.stderr[:120])
    check("--history explains the local archive", "history:" in hist_done.stdout)
    bad = run("--bogus")
    check("unknown flag exits 2", bad.returncode == 2, f"exit={bad.returncode}")
    check("unknown flag explains itself", "unknown option" in bad.stdout + bad.stderr)
    bad_period = run("--plain", "--period", "forever")
    check("bad period exits 2", bad_period.returncode == 2)

    # Wide frames for each view.
    expected = {
        "overview": ["USAGE PULSE", "QUOTA RUNWAY", "TOP MODELS BY SPEND", "AGENT LOAD", "ATTENTION", "1 OVERVIEW", "5 HISTORY"],
        "models": ["PROVIDER MIX", "MODEL ROUTES", "ROUTE DOSSIER", "gpt-6.2-sol", "SHARE"],
        "quotas": ["EXHAUSTED", "RE-AUTH", "UPCOMING RESETS", "CommandCode GOAT", "100.0%", "projected"],
        "agents": ["EFFICIENCY // DERIVED", "AGENT LOAD", "ACCOUNT LEDGER", "TOKEN ANATOMY", "ERROR FORENSICS"],
        "history": ["05  HISTORY", "History is fetched on demand", "Offline and headless"],
    }
    for tab, needles in expected.items():
        lines = frame(["--tab", tab], 160, 44)
        text = "\n".join(lines)
        for needle in needles:
            check(f"{tab} wide frame shows {needle!r}", needle in text)

    # Scripted keys.
    text = "\n".join(frame(["--keys", "2,s"], 160, 44))
    check("--keys 2,s sorts the model table by calls", "CALLS · 36 routes" in text and "52,995" in text)
    text = "\n".join(frame(["--keys", "c,c"], 160, 44))
    check("--keys c,c switches the pulse to spend", "SPEND / day" in text and "TOTAL $453.40" in text)
    text = "\n".join(frame(["--keys", "?"], 160, 44))
    check("--keys ? paints the help dialog", "HELP & KEYMAP" in text and "NAVIGATION" in text)
    text = "\n".join(frame(["--keys", "p"], 160, 44))
    check("--keys p cycles 30D → ALL", "ALL TIME" in text or ("ALL" in text and "CALLS / week" in text))
    text = "\n".join(frame(["--keys", "5"], 160, 44))
    check("--keys 5 opens History without disturbing periods", "05  HISTORY" in text and "30D" in text.splitlines()[0])
    text = "\n".join(frame(["--keys", "5,p,p,p,p"], 160, 44))
    check("period cycling wraps across all four periods while on History", "30D" in text.splitlines()[0])
    text = "\n".join(frame(["--tab", "quotas", "--keys", "j"], 80, 24))
    check("quota scroll J moves the card window", "showing cards 2–" in text)

    # Empty-today and other periods.
    text = "\n".join(frame(["--period", "today"], 160, 44))
    check("empty today period renders zero states honestly", "No activity recorded in this series." in text and "No model routes recorded." in text and "$0.00" in text)
    text = "\n".join(frame(["--period", "all"], 160, 44))
    check("all-time period renders lifetime totals", "$1,883.72" in text and "CALLS / week" in text)

    # Responsive grid: every view, three tight terminal sizes.
    for cols, rows in [(120, 36), (100, 30), (80, 24), (60, 20)]:
        for tab in ("overview", "models", "quotas", "agents", "history"):
            lines = frame(["--tab", tab], cols, rows)
            text = "\n".join(lines)
            check(f"{tab} @ {cols}x{rows} keeps the header", ("KAIUSAGE" in text or "◆ KAI" in text) and "AGENTS" in text)
    # 60-column header must not overlap the period badge.
    head = frame([], 60, 20)[0]
    check("60-column header keeps period and badge readable", head.strip().endswith("● SNAP") and "AGENTS" in head and "  AGENTS" in head, head)

    # Cell dump: exact count and five TSV columns per cell.
    cells = run("--cells", "--width", "100", "--height", "30")
    rows = cells.stdout.splitlines()
    check("--cells emits width*height rows", len(rows) == 100 * 30, f"got {len(rows)}")
    check("--cells rows have five TSV fields", all(len(row.split("\t")) == 5 for row in rows[:2000]))
    symbols = "\n".join(row.split("\t")[0] for row in rows)
    check("--cells contains truecolor styles", "Rgb(" in cells.stdout and all(ch in symbols for ch in "KAIUSAGE") and "◆" in symbols)

    # Fixture path for the live helper.
    fixture = subprocess.run([sys.executable, str(ROOT / "scripts" / "live_snapshot.py"), "--fixture", str(ROOT / "data")],
                             capture_output=True, text=True, timeout=20)
    ok = fixture.returncode == 0
    payload = json.loads(fixture.stdout) if ok else {}
    check("live helper fixture emits four periods", ok and sorted(payload.get("periods", {})) == ["all", "month", "today", "week"])

    print(f"\n{'ALL PASS' if not FAILS else 'FAILURES: ' + str(len(FAILS)) + ' — ' + ', '.join(FAILS[:6])}")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
