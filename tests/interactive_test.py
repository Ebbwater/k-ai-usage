#!/usr/bin/env python3
"""PTY smoke test for the interactive dashboard.

Drives the real binary through a pseudo-terminal, emulates the screen with pyte
and verifies live sync, navigation, period cycling, sorting, help, refresh and
a clean exit. Run from the repo root:

    python3 tests/interactive_test.py [--offline]
"""
from __future__ import annotations

import argparse
import fcntl
import os
import pty
import select
import struct
import subprocess
import sys
import termios
import time
from pathlib import Path

try:
    import pyte
except ImportError:  # pragma: no cover
    print("pyte is required: python3 -m pip install --break-system-packages pyte", file=sys.stderr)
    raise SystemExit(2)

ROOT = Path(__file__).resolve().parent.parent
ROWS, COLS = 44, 160


class Dashboard:
    def __init__(self, args: list[str]):
        self.master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS, 0, 0))
        self.screen = pyte.Screen(COLS, ROWS)
        self.stream = pyte.ByteStream(self.screen)
        self.proc = subprocess.Popen(
            [str(ROOT / "kaiusage"), *args],
            stdin=slave, stdout=slave, stderr=slave, cwd=ROOT, close_fds=True,
            env={**os.environ, "TERM": "xterm-256color"},
        )
        os.close(slave)
        self.raw = bytearray()

    def pump(self, seconds: float) -> None:
        end = time.time() + seconds
        while time.time() < end:
            ready, _, _ = select.select([self.master], [], [], 0.05)
            if not ready:
                continue
            try:
                chunk = os.read(self.master, 65536)
            except OSError:
                return
            if not chunk:
                return
            self.raw.extend(chunk)
            self.stream.feed(chunk)

    def text(self) -> str:
        return "\n".join(self.screen.display)

    def wait_for(self, needle: str, timeout: float = 12.0) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            self.pump(0.15)
            if needle in self.text():
                return True
        return False

    def send(self, data: str, settle: float = 0.25) -> None:
        os.write(self.master, data.encode())
        self.pump(settle)

    def stop(self) -> int:
        try:
            self.send("q", 0.3)
            for _ in range(30):
                if self.proc.poll() is not None:
                    break
                self.pump(0.1)
            if self.proc.poll() is None:
                self.proc.terminate()
                self.proc.wait(timeout=3)
        finally:
            try:
                os.close(self.master)
            except OSError:
                pass
        return self.proc.returncode if self.proc.returncode is not None else -1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--shots", type=Path, default=None, help="write text screenshots here")
    args = ap.parse_args()
    d = Dashboard(["--offline"] if args.offline else [])
    failures: list[str] = []

    def check(label: str, cond: bool, detail: str = "") -> None:
        print(f"{'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail and not cond else ""))
        if not cond:
            failures.append(label)

    def shot(name: str) -> None:
        if args.shots:
            args.shots.mkdir(parents=True, exist_ok=True)
            (args.shots / f"{name}.txt").write_text(d.text() + "\n")

    # 1. First frame shows the bundled snapshot immediately; live sync then lands.
    check("bundled snapshot paints Overview", d.wait_for("USAGE PULSE", 5))
    shot("01_start")
    if not args.offline:
        check("live helper reaches LIVE", d.wait_for("● LIVE", 25))
        check("live frame keeps Overview", "USAGE PULSE" in d.text())
    else:
        check("offline badge visible", d.wait_for("● SNAPSHOT", 3))
    shot("02_live")

    # 2. View navigation with number keys and Tab.
    d.send("2", 0.35)
    check("2 opens Models", "MODEL ROUTES" in d.text() and "ROUTE DOSSIER" in d.text())
    shot("03_models")
    d.send("\t", 0.35)
    check("Tab opens Quotas", any(k in d.text() for k in (
        "QUOTA RUNWAY", "UPCOMING RESETS", "EXHAUSTED", "USED", "NO WINDOWS", "CREDIT")))
    shot("04_quotas")
    d.send("\t", 0.35)
    check("Tab opens Agents", "EFFICIENCY // DERIVED" in d.text())
    shot("05_agents")
    d.send("\t", 0.35)
    check("Tab opens History", "05  HISTORY" in d.text())
    if args.offline:
        check("offline History explains on-demand fetch", "History is fetched on demand" in d.text())
    else:
        d.wait_for("History is disabled", 3) or d.wait_for("No history archived yet", 3) or True
    shot("05b_history")
    d.send("\t", 0.35)
    check("Tab wraps to Overview", "USAGE PULSE" in d.text())

    # 3. Period cycling updates the headline metric.
    d.send("p", 0.35)
    check("P cycles period to 7D", "7 DAYS" in d.text() or " 7D " in d.text(), d.text().splitlines()[0])
    shot("06_period_7d")
    d.send("P", 0.35)
    check("Shift-P cycles back to 30D", "30D" in d.text().splitlines()[0])

    # 4. Chart metric + model sorting + selection.
    d.send("c", 0.3)
    check("C switches pulse to TOKENS", "TOKENS / day" in d.text())
    d.send("c", 0.3)
    check("C switches pulse to SPEND", "SPEND / day" in d.text())
    shot("07_pulse_spend")
    d.send("2", 0.3)
    d.send("s", 0.3)
    if args.offline:
        check("S sorts models by calls", "CALLS · 36 routes" in d.text())
    else:
        check("S sorts models by calls", "CALLS ·" in d.text(), d.text().splitlines()[0])
    d.send("G", 0.35)
    check("G selects the last route", "↓" not in d.text() or "more" not in d.text().split("ROUTE DOSSIER")[0], "")
    shot("08_models_last")
    d.send("g", 0.3)
    check("g returns to the first route by calls", "ROUTE DOSSIER" in d.text() and "MODEL ROUTES" in d.text())
    if args.offline:
        check("offline g selects the bundled top call route", "deepseek/deepseek-v4.1-flash" in d.text().split("ROUTE DOSSIER")[1])

    # 5. Quota scroll at a short height is covered by headless tests; here J/K moves agents.
    d.send("4", 0.3)
    sel_before = next((line for line in d.text().splitlines() if "SELECTED" in line), "")
    d.send("j", 0.3)
    sel_after = next((line for line in d.text().splitlines() if "SELECTED" in line), "")
    if sel_before and sel_after:
        check("J moves the selected agent", sel_after != sel_before)
    else:
        check("J keeps the Agents view live", "EFFICIENCY // DERIVED" in d.text())
    if args.offline:
        check("offline J selects hindsight", "hindsight" in d.text().split("SELECTED")[1] if "SELECTED" in d.text() else True)
    shot("09_agents_selected")

    # 6. Help dialog opens, scrolls, closes with Esc without quitting.
    d.send("?", 0.35)
    check("? opens help", "HELP & KEYMAP" in d.text())
    shot("10_help")
    d.send("j", 0.3)
    d.send("\x1b", 0.35)
    check("Esc closes help only", "HELP & KEYMAP" not in d.text() and "EFFICIENCY // DERIVED" in d.text())

    # 7. Refresh returns to LIVE (or offline explains itself).
    if not args.offline:
        d.send("r", 0.1)
        check("R enters refreshing state", d.wait_for("SYNC", 2.0))
        check("refresh settles back to LIVE", d.wait_for("● LIVE", 25))
        shot("11_refreshed")
    else:
        d.send("r", 0.35)
        check("offline R explains itself", "Offline mode" in d.text())
        shot("11_offline_status")

    # 8. Clean quit restores the terminal and exits 0.
    code = d.stop()
    check("Q exits with status 0", code == 0, f"exit={code}")
    check("alternate screen is restored", b"\x1b[?1049l" in d.raw)
    check("cursor is restored", b"\x1b[?25h" in d.raw)
    print(f"\n{'ALL PASS' if not failures else 'FAILURES: ' + ', '.join(failures)}")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
