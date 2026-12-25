#!/usr/bin/env python3
"""Refresh the bundled four-period snapshot from your tracker host and regenerate app/src/snapshot.blood.

    python3 tools/refresh_snapshot.py              # fetch live from your tracker host (one SSH connection)
    python3 tools/refresh_snapshot.py --local      # use a local aiusage binary
    python3 tools/refresh_snapshot.py --fixture data  # rebuild snapshot.blood from data/*.json only

The dashboard remains usable offline: whatever this writes into data/ and
app/src/snapshot.blood becomes the next binary's bundled baseline.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
META = DATA / "meta.json"
PERIOD_KEYS = ["today", "week", "month", "all"]


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--local", action="store_true", help="fetch with a local aiusage")
    ap.add_argument("--fixture", nargs="?", const="data", help="reuse data/*.json instead of fetching")
    args = ap.parse_args(argv)

    if args.fixture:
        meta = json.loads(META.read_text()) if META.exists() else {"captured_at": "unknown", "source_host": "tracker-host"}
        meta["source_host"] = "tracker-host"
    else:
        cmd = [sys.executable, str(ROOT / "scripts" / "live_snapshot.py")] + (["--local"] if args.local else [])
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        if done.returncode != 0:
            print(done.stderr.strip() or "live_snapshot failed", file=sys.stderr)
            return done.returncode or 1
        payload = json.loads(done.stdout)
        for key in PERIOD_KEYS:
            (DATA / f"{key}.json").write_text(
                json.dumps(payload["periods"][key], ensure_ascii=False, separators=(",", ":")) + "\n"
            )
        meta = json.loads(META.read_text()) if META.exists() else {}
        meta["captured_at"] = payload["captured_at"]
        meta["source_host"] = payload["source_host"]
        meta["source"] = "aiusage --json --period {today,7d,30d,all}"
        meta["note"] = f"Bundled read-only snapshot captured from {payload['source_host']} on {payload['captured_at']}."
        META.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n")

    gen = subprocess.run([sys.executable, str(ROOT / "tools" / "gen_snapshot.py")], capture_output=True, text=True)
    sys.stdout.write(gen.stdout)
    if gen.returncode != 0:
        sys.stderr.write(gen.stderr)
        return gen.returncode
    print(f"captured_at={meta.get('captured_at')} source={meta.get('source_host', 'tracker-host')}")
    for key in PERIOD_KEYS:
        u = json.loads((DATA / f"{key}.json").read_text())["usage"]
        print(f"  {key:5s} calls={u.get('calls', 0):>7,}  spend=${u.get('cost', 0.0):>8.2f}  tokens={u.get('input', 0) + u.get('output', 0):>13,}")
    print("next: make build && make test")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
