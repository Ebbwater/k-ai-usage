#!/usr/bin/env python3
"""Fit a dep-free token price table from gateway `aiusage --json` snapshots.

The local tracker (local_aiusage.py) cannot ask a magpie gateway for prices
when none is running, and agent state files (OpenCode DB, Hermes, ...) store
tokens but usually no per-call cost. This tool turns snapshots you already
have -- bundled data/*.json, a saved gateway response, `aiusage --json`
output from a gateway host -- into scripts/prices.json: per-1M-token rates
{input, output, cache_read, cache_write} per model, fitted by least squares
against observed (tokens, cost) rows. Reasoning tokens are billed at the
output rate (that is how the gateway rows fit).

No network, no third-party packages: re-run any time a gateway host or a
fresh snapshot is available, then the local tracker prices identically
without the gateway.

Usage:
  python3 scripts/fit_prices.py data/week.json data/month.json data/all.json
  python3 scripts/fit_prices.py gateway-30d.json --out scripts/prices.json
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys


def _models_of(doc) -> list[dict]:
    if not isinstance(doc, dict):
        return []
    usage = doc.get("usage") if isinstance(doc.get("usage"), dict) else doc
    models = usage.get("models") if isinstance(usage, dict) else None
    return [m for m in models if isinstance(m, dict)] if isinstance(models, list) else []


def _basename(model: str) -> str:
    parts = [p for p in (model or "").strip().lower().split("/") if p]
    return parts[-1] if parts else "unknown"


def _features(row: dict) -> list[float]:
    """Per-1M-token feature vector matching the fitted cost model."""
    return [
        float(row.get("input") or 0) / 1e6,
        (float(row.get("output") or 0) + float(row.get("reasoning") or 0)) / 1e6,
        float(row.get("cache_read") or 0) / 1e6,
        float(row.get("cache_write") or 0) / 1e6,
    ]


def _solve(rows: list[tuple[list[float], float]]) -> list[float]:
    """Least squares via normal equations + Gaussian elimination (ridge 1e-9)."""
    n = 4
    a = [[0.0] * n for _ in range(n)]
    b = [0.0] * n
    for x, y in rows:
        for i in range(n):
            b[i] += x[i] * y
            for j in range(n):
                a[i][j] += x[i] * x[j]
    for i in range(n):
        a[i][i] += 1e-9
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(m[r][c]))
        m[c], m[piv] = m[piv], m[c]
        d = m[c][c] or 1e-12
        for j in range(c, n + 1):
            m[c][j] /= d
        for r in range(n):
            if r != c:
                f = m[r][c]
                for j in range(c, n + 1):
                    m[r][j] -= f * m[c][j]
    return [max(0.0, m[i][n]) for i in range(n)]


def _distinct(rows: list[dict]) -> list[dict]:
    """Drop exact-duplicate observations (nested snapshots repeat the same rows)."""
    seen: dict[tuple, dict] = {}
    for r in rows:
        key = (r.get("calls"), r.get("input"), r.get("output"), r.get("reasoning"),
               r.get("cache_read"), r.get("cache_write"), round(float(r.get("cost") or 0), 6))
        seen.setdefault(key, r)
    return list(seen.values())


def _fit(rows: list[dict]) -> dict | None:
    """Fit one model family; return a price entry or None when unreliable.

    A 4-parameter fit needs several *distinct* observations: with only one or
    two unique token mixes the rates are under-determined (perfect fit,
    meaningless decomposition), so those models stay unpriced instead.
    """
    usable = _distinct([r for r in rows if float(r.get("cost") or 0) > 0])
    if len(usable) < 4:
        return None
    pairs = [(_features(r), float(r["cost"])) for r in usable]
    coef = _solve(pairs)
    # cache_write is usually unobserved (all zeros): fall back to the input rate.
    if all(p[0][3] == 0 for p in pairs):
        coef[3] = coef[0]
    errors = []
    for x, y in pairs:
        pred = sum(c * v for c, v in zip(coef, x))
        if y > 0:
            errors.append(abs(pred - y) / y)
    if not errors or statistics.median(errors) > 0.25:
        return None
    return {
        "input": round(coef[0], 6),
        "output": round(coef[1], 6),
        "cache_read": round(coef[2], 6),
        "cache_write": round(coef[3], 6),
        "samples": len(usable),
        "median_err_pct": round(100.0 * statistics.median(errors), 1),
    }


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("snapshots", nargs="+", help="aiusage --json files (usage.models rows)")
    ap.add_argument("--out", default="", help="output path (default: prices.json beside this script)")
    ap.add_argument("--min-samples", type=int, default=4,
                    help="minimum distinct observations per model (default 4)")
    args = ap.parse_args(argv)

    by_model: dict[str, list[dict]] = {}
    by_provider_model: dict[str, list[dict]] = {}
    for path in args.snapshots:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        for row in _models_of(doc):
            model = str(row.get("model") or "")
            if not model or _basename(model).endswith("-free"):
                continue
            by_model.setdefault(_basename(model), []).append(row)
            provider = str(row.get("provider") or "").strip().lower()
            if provider:
                by_provider_model.setdefault(f"{provider}/{_basename(model)}", []).append(row)

    models: dict[str, dict] = {}
    for key in sorted(by_model):
        entry = _fit(by_model[key])
        if entry and entry["samples"] >= args.min_samples:
            models[key] = entry
    for key in sorted(by_provider_model):
        entry = _fit(by_provider_model[key])
        if entry and entry["samples"] >= args.min_samples:
            models[key] = entry

    out = args.out or os.path.join(os.path.dirname(os.path.abspath(__file__)), "prices.json")
    payload = {
        "_meta": {
            "generated_by": "scripts/fit_prices.py",
            "sources": [os.path.basename(p) for p in args.snapshots],
            "note": (
                "Per-1M-token USD rates fitted from gateway aiusage snapshots "
                "(reasoning billed at output rate; cache_write falls back to the "
                "input rate when unobserved). Used by local_aiusage.py only when "
                "a source recorded no cost; free models are recognized by name."
            ),
        },
        "models": models,
    }
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, sort_keys=True)
        fh.write("\n")
    print(f"wrote {out}: {len(models)} priced models from {len(args.snapshots)} snapshot(s)")
    for key in sorted(models):
        e = models[key]
        print(f"  {key:55} in={e['input']:<8} out={e['output']:<8} cacheR={e['cache_read']:<8} n={e['samples']} err={e['median_err_pct']}%")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
