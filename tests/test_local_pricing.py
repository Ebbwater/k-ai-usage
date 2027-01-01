#!/usr/bin/env python3
"""Tests for the dep-free local tracker: pricing, adapters, gateway merge.

Run: python3 tests/test_local_pricing.py
Fixtures are temp SQLite/JSONL state files; no network, no gateway needed.
"""
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import fit_prices  # noqa: E402
import local_aiusage as la  # noqa: E402

NOW = time.time()
IDS = {
    "host": "testhost",
    "codex": "testhost/codex/acct1",
    "anthropic": "testhost/anthropic/user@example.com",
    "refs": {},
}


def make_opencode_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute("create table session_message (session_id text, time_created integer, type text, data text)")
    rows = [
        # Priced-by-table DeepSeek: DB cost is 0 (the overview bug this fixes).
        ("s1", NOW, {"model": {"providerID": "opencode-go", "id": "deepseek-v4.1-flash"},
                     "tokens": {"input": 1_000_000, "output": 500_000, "reasoning": 0,
                                "cache": {"read": 2_000_000, "write": 0}},
                     "cost": 0, "time": {"created": int(NOW * 1000)}}),
        # Genuinely free.
        ("s1", NOW, {"model": {"providerID": "opencode", "id": "deepseek-v4.1-flash-free"},
                     "tokens": {"input": 900_000, "output": 100_000, "reasoning": 0,
                                "cache": {"read": 0, "write": 0}},
                     "cost": 0, "time": {"created": int(NOW * 1000)}}),
        # No source cost, no price entry: must surface as unpriced, not $0-priced.
        ("s2", NOW, {"model": {"providerID": "opencode-go", "id": "unknown-internal-1"},
                     "tokens": {"input": 10_000, "output": 1_000, "reasoning": 0,
                                "cache": {"read": 0, "write": 0}},
                     "cost": 0, "time": {"created": int(NOW * 1000)}}),
        # Magpie-routed paid DeepSeek (variant suffix + nested route prefix).
        ("s3", NOW, {"model": {"providerID": "magpie", "id": "commandcode/deepseek/deepseek-v4.1-flash-fast"},
                     "tokens": {"input": 1_000_000, "output": 0, "reasoning": 0,
                                "cache": {"read": 0, "write": 0}},
                     "cost": 0, "time": {"created": int(NOW * 1000)}}),
    ]
    for sid, ts, obj in rows:
        conn.execute("insert into session_message values (?,?,?,?)",
                     (sid, int(ts * 1000), "assistant", json.dumps(obj)))
    conn.commit()
    conn.close()


def make_hermes_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "create table session_model_usage (session_id text, model text, billing_provider text,"
        " billing_mode text, api_call_count integer, input_tokens integer, output_tokens integer,"
        " cache_read_tokens integer, cache_write_tokens integer, reasoning_tokens integer,"
        " estimated_cost_usd real, actual_cost_usd real, first_seen real, last_seen real)")
    conn.execute("insert into session_model_usage values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 ("hs1", "claude-opus-5-6", "anthropic", "subscription", 7, 1000, 500, 0, 0, 0,
                  13.37, 0.0, NOW - 500, NOW - 100))
    conn.commit()
    conn.close()


def make_claude_tree(root: Path) -> None:
    proj = root / "proj"
    proj.mkdir(parents=True)
    line = {
        "type": "assistant", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW)),
        "sessionId": "cs1",
        "message": {"model": "claude-sonnet-5-5",
                    "usage": {"input_tokens": 2000, "output_tokens": 300,
                              "cache_read_input_tokens": 4000, "cache_creation_input_tokens": 100}},
    }
    (proj / "cs1.jsonl").write_text(json.dumps(line) + "\nnot json\n")


def make_codex_tree(root: Path) -> None:
    sess = root / "2026" / "01" / "01"
    sess.mkdir(parents=True)
    lines = [
        {"type": "session_meta", "timestamp": "2026-01-01T00:00:00Z", "payload": {"id": "codex-sess-1"}},
        {"type": "turn_context", "timestamp": "2026-01-01T00:00:00Z", "payload": {"model": "gpt-6-luna"}},
        {"type": "event_msg", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW)),
         "payload": {"type": "token_count", "info": {
             "total_token_usage": {"input_tokens": 9_999_999, "output_tokens": 9_999_999, "cached_input_tokens": 0},
             "last_token_usage": {"input_tokens": 1_000_000, "cached_input_tokens": 500_000,
                                  "output_tokens": 100_000, "reasoning_output_tokens": 0}}}},
    ]
    (sess / "rollout-2026-01-01T00-00-00-codex-sess-1.jsonl").write_text(
        "\n".join(json.dumps(x) for x in lines) + "\n")


class FixtureBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.oc_db = root / "opencode.db"
        self.hermes_db = root / "state.db"
        self.claude_dir = root / "claude-projects"
        self.codex_dir = root / "codex-sessions"
        make_opencode_db(self.oc_db)
        make_hermes_db(self.hermes_db)
        make_claude_tree(self.claude_dir)
        make_codex_tree(self.codex_dir)
        self._saved = {k: getattr(la, k) for k in
                       ("OPENCODE_DB", "HERMES_STATE_DB", "CLAUDE_PROJECTS_DIR",
                        "CODEX_SESSIONS_DIR", "XDG_CONFIG", "MAGPIE_GATEWAY")}
        la.OPENCODE_DB = str(self.oc_db)
        la.HERMES_STATE_DB = str(self.hermes_db)
        la.CLAUDE_PROJECTS_DIR = str(self.claude_dir)
        la.CODEX_SESSIONS_DIR = str(self.codex_dir)
        la.XDG_CONFIG = str(root / "empty-config")  # no local-provider detection
        la.MAGPIE_GATEWAY = ""
        la._LOCAL_PROVIDERS_CACHE.clear()
        la._PRICES_CACHE.clear()

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(la, k, v)
        la._LOCAL_PROVIDERS_CACHE.clear()
        la._PRICES_CACHE.clear()
        self.tmp.cleanup()


class TestPricing(FixtureBase):
    def _event(self, provider, model, calls=1, cost=0.0, **tokens):
        ev = la._base_event()
        ev.update({"provider": provider, "model": model, "calls": calls, "cost": cost,
                   "input": tokens.get("input", 0), "output": tokens.get("output", 0),
                   "reasoning": tokens.get("reasoning", 0),
                   "cache_read": tokens.get("cache_read", 0),
                   "cache_write": tokens.get("cache_write", 0)})
        la._apply_price(ev)
        return ev

    def test_source_cost_wins(self):
        ev = self._event("anthropic", "deepseek-v4.1-flash", cost=2.5, input=10**6)
        self.assertEqual(ev["cost"], 2.5)
        self.assertEqual(ev["_cost_source"], "source")

    def test_deepseek_priced_from_table(self):
        ev = self._event("opencode-go", "deepseek-v4.1-flash",
                         input=1_000_000, output=500_000, cache_read=2_000_000)
        self.assertEqual(ev["_cost_source"], "price-table")
        self.assertEqual(ev["unpriced"], 0)
        # opencode-go/deepseek-v4.1-flash provider rates from prices.json:
        # 1M*$0.0879 + 0.5M*$0.5436 + 2M*$0.0034 ~= $0.366
        self.assertAlmostEqual(ev["cost"], 0.366, delta=0.02)

    def test_magpie_nested_variant_priced(self):
        ev = self._event("magpie", "commandcode/deepseek/deepseek-v4.1-flash-fast", input=10**6)
        self.assertEqual(ev["_cost_source"], "price-table")
        self.assertGreater(ev["cost"], 0)

    def test_free_model_stays_zero_priced(self):
        ev = self._event("opencode", "deepseek-v4.1-flash-free", input=10**6, output=10**5)
        self.assertEqual(ev["cost"], 0.0)
        self.assertEqual(ev["unpriced"], 0)
        self.assertEqual(ev["_cost_source"], "free")

    def test_unknown_is_unpriced_by_calls(self):
        ev = self._event("opencode-go", "unknown-internal-1", calls=7, input=10**4)
        self.assertEqual(ev["cost"], 0.0)
        self.assertEqual(ev["unpriced"], 7)
        self.assertEqual(ev["_cost_source"], "unpriced")


class TestAdapters(FixtureBase):
    def test_all_adapters_contribute(self):
        snap = la.build_snapshot("30d", NOW, IDS)
        u = snap["usage"]
        by_model = {(m["provider"], m["model"]): m for m in u["models"]}

        flash = by_model[("opencode-go", "deepseek-v4.1-flash")]
        self.assertGreater(flash["cost"], 0.20)          # was $0 before pricing
        self.assertEqual(flash["unpriced"], 0)

        free = by_model[("opencode", "deepseek-v4.1-flash-free")]
        self.assertEqual(free["cost"], 0.0)
        self.assertEqual(free["unpriced"], 0)

        unknown = by_model[("opencode-go", "unknown-internal-1")]
        self.assertEqual(unknown["unpriced"], 1)

        anthropic = by_model[("anthropic", "claude-opus-5-6")]
        self.assertAlmostEqual(anthropic["cost"], 13.37)  # Hermes estimate kept

        claude = by_model[("anthropic", "claude-sonnet-5-5")]
        self.assertEqual(claude["calls"], 1)
        self.assertEqual(claude["cache_read"], 4000)

        codex = by_model[("codex", "gpt-6-luna")]
        self.assertEqual(codex["calls"], 1)
        # last_token_usage only: input 1M total - 500k cached = 500k, not the 9.99M cumulative.
        self.assertEqual(codex["input"], 500_000)
        self.assertEqual(codex["cache_read"], 500_000)
        self.assertGreater(codex["cost"], 0)              # price table hit

        agents = {a["agent"] for a in u["agents"]}
        self.assertTrue({"opencode", "hermes", "claude-code", "codex"} <= agents)
        self.assertTrue(any(n.startswith("cost sources") for n in snap["notes"]))

    def test_gateway_merge_no_double_count(self):
        # Gateway already reports opencode-go DeepSeek; local covered rows must
        # be dropped, uncovered Hermes/Claude/Codex rows must still appear.
        gw_series = []
        for _ in range(30):
            row = la._empty_totals()
            row.update({"time": "x", "label": "x"})
            gw_series.append(row)
        gw = {**la._empty_totals(), "calls": 100, "cost": 20.0, "series": gw_series, "sessionCount": 5,
              "models": [{**la._empty_totals(), "provider": "opencode-go",
                          "model": "deepseek-v4.1-flash", "calls": 100, "cost": 20.0}],
              "agents": [], "accounts": [], "path": "gateway:test"}
        pack = la.build_usage("30d", NOW, IDS, gw_usage=gw)
        u = pack["usage"]
        flash_rows = [m for m in u["models"] if m["model"] == "deepseek-v4.1-flash"]
        self.assertEqual(len(flash_rows), 1)              # gateway row only, local dropped
        self.assertEqual(flash_rows[0]["calls"], 100)
        self.assertEqual(flash_rows[0]["cost"], 20.0)
        self.assertIn(("anthropic", "claude-opus-5-6"),
                      {(m["provider"], m["model"]) for m in u["models"]})
        self.assertEqual(u["calls"], 100 + u["models"][-1]["calls"] * 0 + sum(
            m["calls"] for m in u["models"] if m["model"] != "deepseek-v4.1-flash"))


class TestFitPrices(unittest.TestCase):
    def test_recovers_known_rates(self):
        rows = []
        for inp, out, cr in [(10, 2, 100), (5, 8, 50), (20, 1, 10), (1, 3, 300), (8, 8, 0)]:
            row = {"provider": "p", "model": "some/deepseek-v4.1-flash", "calls": 10,
                   "input": inp * 10**6, "output": out * 10**6, "reasoning": 0,
                   "cache_read": cr * 10**6, "cache_write": 0}
            row["cost"] = inp * 0.10 + out * 0.40 + cr * 0.01
            rows.append(row)
        entry = fit_prices._fit(rows)
        self.assertIsNotNone(entry)
        self.assertAlmostEqual(entry["input"], 0.10, delta=0.02)
        self.assertAlmostEqual(entry["output"], 0.40, delta=0.05)
        self.assertAlmostEqual(entry["cache_read"], 0.01, delta=0.005)

    def test_underdetermined_samples_rejected(self):
        rows = [{"input": 10**6, "output": 0, "reasoning": 0, "cache_read": 0,
                 "cache_write": 0, "cost": 1.0, "calls": 1}] * 2  # identical dupes
        self.assertIsNone(fit_prices._fit(rows))


if __name__ == "__main__":
    unittest.main(verbosity=2)
