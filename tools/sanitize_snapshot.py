#!/usr/bin/env python3
"""Write an anonymized copy of data/ suitable for a public repo/demo.

Every email address is replaced with a role-based example.com placeholder
(alice/bob/ops by index of first appearance), host identifiers are
generalized, and account UUIDs are stubbed. Shapes and magnitudes are
preserved so layouts exercise the same paths. The real snapshot this was
derived from is not shipped in public history.

    python3 tools/sanitize_snapshot.py [outdir]   # default: demo-data/
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
UUID_RE = re.compile(r"nas_user:[0-9a-f-]{36}")
ROLES = ["alice", "bob", "ops", "carol", "dave"]


def sanitize(obj):
    text = json.dumps(obj, ensure_ascii=False)
    seen: dict[str, str] = {}

    def repl(match: re.Match) -> str:
        original = match.group(0)
        if original not in seen:
            local = original.split("@", 1)[0].lower()
            if "admin" in local or "ops" in local:
                role = "ops"
            else:
                role = ROLES[min(len(seen), len(ROLES) - 1)]
            seen[original] = f"{role}@example.com"
        return seen[original]

    text = EMAIL_RE.sub(repl, text)
    text = text.replace("tracker-host", "tracker-host")
    text = UUID_RE.sub("nas_user:demo-user-id", text)
    return json.loads(text)


def main(argv: list[str]) -> int:
    out = Path(argv[1]) if len(argv) > 1 else ROOT / "demo-data"
    out.mkdir(parents=True, exist_ok=True)
    for key in ("today", "week", "month", "all"):
        payload = sanitize(json.loads((DATA / f"{key}.json").read_text()))
        (out / f"{key}.json").write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
    meta = json.loads((DATA / "meta.json").read_text())
    meta["note"] = "Sanitized demo snapshot: account labels anonymized; magnitudes preserved."
    meta["source_host"] = "tracker-host"
    (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
    print(f"sanitized demo snapshot written to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
