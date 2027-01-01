#!/usr/bin/env python3
"""Local tracker checks against temporary SQLite fixtures."""
from __future__ import annotations

import base64
import datetime as dt
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "local_aiusage.py"


def fake_jwt(account_id: str, plan: str) -> str:
    def enc(obj):
        raw = json.dumps(obj, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")
    return enc({"alg": "none"}) + "." + enc({"https://api.openai.com/auth": {
        "chatgpt_account_id": account_id, "chatgpt_plan_type": plan}}) + ".sig"


class LocalTrackerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.now = dt.datetime(2027, 1, 1, 12, 0, 0).astimezone()
        self.opencode = self.dir / "opencode.db"
        self.hermes = self.dir / "state.db"
        self.auth = self.dir / "auth.json"
        self.claude = self.dir / "claude.json"
        self._make_dbs()

    def _make_dbs(self):
        c = sqlite3.connect(self.opencode)
        c.execute("create table session_message(session_id text, type text, time_created integer, data text)")
        def msg(session, when: dt.datetime, provider: str, model: str, input_t: int, output_t: int,
                cost: float = 0.0, finish: str = "stop"):
            ts = int(when.timestamp() * 1000)
            data = {
                "agent": "build", "finish": finish,
                "model": {"id": model, "providerID": provider},
                "tokens": {"input": input_t, "output": output_t, "reasoning": 3,
                           "cache": {"read": 50, "write": 2}},
                "cost": cost,
                "time": {"created": ts, "firstToken": ts + 100, "completed": ts + 500},
            }
            c.execute("insert into session_message values (?,?,?,?)",
                      (session, "assistant", ts, json.dumps(data)))
        today = self.now.replace(hour=10, minute=0, second=0, microsecond=0)
        yday = today - dt.timedelta(days=1)
        old = today - dt.timedelta(days=20)
        msg("s1", today, "opencode-go", "deepseek-v4.1-flash", 1000, 200, 0.25)
        msg("s1", today, "magpie", "group/auto-gpt", 300, 40, 0.0)
        msg("s2", yday, "l-glimmer", "glimmer-1.5", 500, 100, 0.0)
        msg("s3", old, "opencode", "muse-ember", 700, 150, 0.0, finish="error")
        c.commit(); c.close()

        h = sqlite3.connect(self.hermes)
        h.execute(
            "create table session_model_usage(session_id text, model text, billing_provider text, "
            "billing_mode text, api_call_count integer, input_tokens integer, output_tokens integer, "
            "cache_read_tokens integer, cache_write_tokens integer, reasoning_tokens integer, "
            "estimated_cost_usd real, actual_cost_usd real, first_seen real, last_seen real)"
        )
        def hrow(session, when, provider, model, calls, inp, out, cost=0.0, mode=""):
            h.execute("insert into session_model_usage values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (session, model, provider, mode, calls, inp, out, 400, 0, 20, cost, cost,
                       when.timestamp(), when.timestamp()))
        hrow("h1", today, "openai-codex", "gpt-6.3-astra-900k", 4, 2000, 300, 0.0, "subscription_included")
        hrow("h1", today, "anthropic", "claude-opus-5-6", 2, 800, 150, 1.5)
        hrow("h2", yday, "commandcode", "deepseek-fast", 3, 600, 100, 0.0)
        h.commit(); h.close()

        self.auth.write_text(json.dumps({
            "providers": {},
            "credential_pool": {
                "openai-codex": [{"id": "abc", "label": "device_code",
                                  "access_token": fake_jwt("a1b2c3d4-0000-0000", "pro")}],
                "commandcode": [{"id": "092469", "label": "COMMANDCODE_API_KEY"}],
                "opencode-go": [{"id": "e12c34", "label": "OPENCODE_GO_API_KEY"}],
            },
        }), encoding="utf-8")
        self.claude.write_text(json.dumps({
            "oauthAccount": {"emailAddress": "hello@local.test", "organizationType": "pro"}
        }), encoding="utf-8")

    def run_tracker(self, period: str) -> dict:
        env = {
            **os.environ,
            "OPENCODE_DB": str(self.opencode),
            "HERMES_STATE_DB": str(self.hermes),
            "HERMES_AUTH_PATH": str(self.auth),
            "CLAUDE_JSON": str(self.claude),
            "CLAUDE_CREDENTIALS": str(self.dir / "missing-creds.json"),
            "ANTHROPIC_USAGE_DISABLE": "1",
            "ANTHROPIC_CACHE_FILE": str(self.dir / "anthropic-cache.json"),
            "CODEX_USAGE_DISABLE": "1",
            "CODEX_CACHE_FILE": str(self.dir / "codex-cache.json"),
            "AGY_USAGE_DISABLE": "1",
            "AGY_CACHE_FILE": str(self.dir / "agy-cache.json"),
            "MAGPIE_GATEWAY": "http://127.0.0.1:1",  # nothing listening: force local-DB mode
            "KAIUSAGE_CLAUDE_PROJECTS_DIR": str(self.dir / "missing-claude-projects"),
            "KAIUSAGE_CODEX_SESSIONS_DIR": str(self.dir / "missing-codex-sessions"),
            "AIUSAGE_LOCAL_HOST": "node-a",
        }
        done = subprocess.run(
            [sys.executable, str(SCRIPT), "--json", "--period", period, "--now", str(self.now.timestamp())],
            capture_output=True, text=True, timeout=20, env=env,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_today_rollup_is_local_and_accounts_are_host_prefixed(self):
        snap = self.run_tracker("today")
        u = snap["usage"]
        self.assertEqual(u["period"], "today")
        self.assertEqual(u["bucket"], "hour")
        self.assertEqual(len(u["series"]), 24)
        # 2 OpenCode messages today + Hermes 4 codex + 2 anthropic calls today.
        self.assertEqual(u["calls"], 2 + 4 + 2)
        self.assertEqual(u["input"], 1000 + 300 + 2000 + 800)
        self.assertAlmostEqual(u["cost"], 0.25 + 1.5)
        self.assertEqual(u["errors"], 0)
        accounts = {a["provider"]: a["account"] for a in u["accounts"]}
        self.assertEqual(accounts["codex"], "node-a/codex/a1b2c3d4")
        self.assertEqual(accounts["anthropic"], "node-a/anthropic/hello@local.test")
        self.assertEqual(accounts["opencode-go"], "node-a/opencode-go/OPENCODE_GO_API_KEY")
        self.assertEqual(accounts["magpie"], "node-a/opencode/magpie")
        for a in u["accounts"]:
            self.assertTrue(a["account"].startswith("node-a/"), a)
        agents = {a["id"]: a for a in u["agents"]}
        self.assertIn("opencode", agents)
        self.assertIn("hermes", agents)
        self.assertIn("node-a", agents["opencode"]["name"])
        models = [m for m in u["models"] if m["provider"] == "magpie"]
        self.assertEqual(len(models), 1)
        self.assertEqual(models[0]["unpriced"], 1)
        self.assertEqual(snap["quotas"], [])
        self.assertEqual(snap["groups"], [])

    def test_7d_and_30d_include_prior_days_without_mixing_hosts(self):
        u7 = self.run_tracker("7d")["usage"]
        self.assertEqual(u7["bucket"], "day")
        self.assertEqual(len(u7["series"]), 7)
        self.assertEqual(u7["calls"], 8 + 1 + 3)  # today 8 + yesterday 1 opencode + 3 commandcode
        self.assertEqual(u7["errors"], 0)
        u30 = self.run_tracker("30d")["usage"]
        self.assertEqual(u30["bucket"], "day")
        self.assertEqual(len(u30["series"]), 30)
        self.assertEqual(u30["calls"], 12 + 1)
        self.assertEqual(u30["errors"], 1)  # the old failed OpenCode message
        accounts = {a["provider"]: a["account"] for a in u30["accounts"]}
        self.assertEqual(accounts["l-glimmer"], "node-a/opencode/l-glimmer")
        self.assertEqual(accounts["opencode"], "node-a/opencode/opencode")
        self.assertEqual(accounts["commandcode"], "node-a/commandcode/COMMANDCODE_API_KEY")
        for a in u30["accounts"]:
            self.assertTrue(a["account"].startswith("node-a/"), a)
        # No foreign-host account labels leak into the local view.
        text = json.dumps(u30)
        self.assertNotIn("foreign-account@example.test", text)
        self.assertNotIn("other-host/", text)

    def test_all_uses_weekly_buckets(self):
        u = self.run_tracker("all")["usage"]
        self.assertEqual(u["bucket"], "week")
        self.assertGreaterEqual(len(u["series"]), 3)
        self.assertEqual(u["calls"], 13)
        self.assertIn("node-a/", json.dumps(u["accounts"]))

    def test_anthropic_quota_mapping_keeps_local_identity(self):
        spec = importlib.util.spec_from_file_location("local_aiusage_test", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        usage = {"limits": [
            {"kind": "session", "percent": 40, "resets_at": "2027-01-01T21:00:00+00:00"},
            {"kind": "weekly_all", "percent": 12, "resets_at": "2027-01-02T16:00:00+00:00"},
        ]}
        entry = mod._anthropic_entry(usage, "node-a/anthropic/hello@local.test", "pro")
        self.assertEqual(entry["user"], "node-a/anthropic/hello@local.test")
        self.assertEqual(entry["plan"], "pro")
        self.assertEqual([w["name"] for w in entry["windows"]], ["5 hours", "7 days"])
        codex_payload = {"plan_type": "self_serve_business_prolite", "rate_limit": {
            "primary_window": {"used_percent": 4, "limit_window_seconds": 604800,
                               "reset_at": 1799431599},
            "secondary_window": {"used_percent": 12, "limit_window_seconds": 18000,
                                 "reset_at": 1798840000},
        }}
        ce = mod._codex_entry_from_usage(codex_payload, "node-b/codex/1a2b3c4d")
        self.assertEqual(ce["provider"], "codex")
        self.assertEqual(ce["user"], "node-b/codex/1a2b3c4d")
        self.assertEqual([w["name"] for w in ce["windows"]], ["7 days", "5 hours"])
        self.assertTrue(ce["windows"][0]["resetsAt"].endswith("Z"))
        self.assertEqual([w["used"] for w in ce["windows"]], [4.0, 12.0])

    def test_host_is_agnostic_and_all_discovered_providers_get_host_prefix(self):
        # Rebuild DB rows with a different host and many provider IDs.
        c = sqlite3.connect(self.opencode)
        c.execute("delete from session_message")
        ts = int(self.now.replace(hour=9, minute=0, second=0, microsecond=0).timestamp() * 1000)
        providers = ["opencode-go", "opencode", "opencode-zen-free", "magpie", "basalt",
                     "l-glimmer", "nous", "commandcode", "openai-codex", "anthropic",
                     "ollama-cloud", "zcode", "qoder", "anyrouter", "brand-new-provider"]
        for i, prov in enumerate(providers):
            data = {"agent": "build", "finish": "stop", "model": {"id": f"m{i}", "providerID": prov},
                    "tokens": {"input": 10, "output": 5, "cache": {"read": 1, "write": 0}},
                    "cost": 0.01, "time": {"created": ts + i}}
            c.execute("insert into session_message values (?,?,?,?)",
                      (f"s-{i}", "assistant", ts + i, json.dumps(data)))
        c.commit(); c.close()
        h = sqlite3.connect(self.hermes)
        h.execute("delete from session_model_usage")
        hrow = ("insert into session_model_usage values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)")
        for prov in ("openai-codex", "anthropic", "commandcode", "nous", "brand-new-hermes"):
            h.execute(hrow, (f"h-{prov}", "m", prov, "", 1, 10, 5, 0, 0, 0, 0.0, 0.0,
                             self.now.timestamp(), self.now.timestamp()))
        h.commit(); h.close()
        env = {
            **os.environ,
            "OPENCODE_DB": str(self.opencode), "HERMES_STATE_DB": str(self.hermes),
            "HERMES_AUTH_PATH": str(self.auth), "CLAUDE_JSON": str(self.claude),
            "CLAUDE_CREDENTIALS": str(self.dir / "missing.json"),
            "ANTHROPIC_USAGE_DISABLE": "1", "CODEX_USAGE_DISABLE": "1", "AGY_USAGE_DISABLE": "1",
            "ANTHROPIC_CACHE_FILE": str(self.dir / "a.json"),
            "CODEX_CACHE_FILE": str(self.dir / "c.json"),
            "MAGPIE_GATEWAY": "http://127.0.0.1:1",
            "AIUSAGE_LOCAL_HOST": "node-b",
        }
        done = subprocess.run(
            [sys.executable, str(SCRIPT), "--json", "--period", "today", "--now", str(self.now.timestamp())],
            capture_output=True, text=True, timeout=20, env=env,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        u = json.loads(done.stdout)["usage"]
        accounts = {a["provider"]: a["account"] for a in u["accounts"]}
        for provider in ("opencode-go", "opencode", "opencode-zen-free", "magpie", "basalt",
                         "l-glimmer", "nous-portal", "commandcode", "codex", "anthropic",
                         "ollama-cloud", "zcode", "qoder", "anyrouter", "brand-new-provider",
                         "brand-new-hermes"):
            self.assertIn(provider, accounts)
            self.assertTrue(accounts[provider].startswith("node-b/"), (provider, accounts[provider]))
        self.assertEqual(accounts["codex"], "node-b/codex/a1b2c3d4")
        self.assertEqual(accounts["anthropic"], "node-b/anthropic/hello@local.test")
        self.assertEqual(accounts["commandcode"], "node-b/commandcode/COMMANDCODE_API_KEY")

    def test_standard_paths_are_auto_discovered_without_machine_specific_env(self):
        home = self.dir / "home"
        xdg_data = self.dir / "xdg-data"
        xdg_cache = self.dir / "xdg-cache"
        (home / ".hermes").mkdir(parents=True)
        (xdg_data / "opencode").mkdir(parents=True)
        shutil.copy(self.opencode, xdg_data / "opencode" / "opencode.db")
        shutil.copy(self.hermes, home / ".hermes" / "state.db")
        shutil.copy(self.auth, home / ".hermes" / "auth.json")
        shutil.copy(self.claude, home / ".claude.json")
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("KAIUSAGE_", "ANTHROPIC_", "CODEX_", "MAGPIE_"))}
        env.update({
            "HOME": str(home), "XDG_DATA_HOME": str(xdg_data), "XDG_CACHE_HOME": str(xdg_cache),
            "PATH": os.environ.get("PATH", ""),
            "ANTHROPIC_USAGE_DISABLE": "1", "CODEX_USAGE_DISABLE": "1", "AGY_USAGE_DISABLE": "1",
            "MAGPIE_GATEWAY": "http://127.0.0.1:1",
            "AIUSAGE_LOCAL_HOST": "node-e",
        })
        done = subprocess.run(
            [sys.executable, str(SCRIPT), "--json", "--period", "today", "--now", str(self.now.timestamp())],
            capture_output=True, text=True, timeout=20, env=env,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        u = json.loads(done.stdout)["usage"]
        self.assertEqual(u["calls"], 8)
        accounts = {a["provider"]: a["account"] for a in u["accounts"]}
        self.assertEqual(accounts["codex"], "node-e/codex/a1b2c3d4")
        self.assertEqual(accounts["anthropic"], "node-e/anthropic/hello@local.test")
        self.assertEqual(accounts["opencode-go"], "node-e/opencode-go/OPENCODE_GO_API_KEY")

    def test_local_gateway_is_used_when_present(self):
        import http.server
        import threading

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                if self.path.startswith("/v1/magpie/usage"):
                    period = self.path.split("period=")[-1].split("&")[0]
                    body = {"period": period, "since": "2027-01-01T00:00:00-08:00", "calls": 77,
                            "errors": 0, "retried": 0, "input": 10, "output": 5, "cache_read": 0,
                            "cache_write": 0, "reasoning": 0, "cost": 1.25, "unpriced": 0,
                            "timed": 0, "ttft_ms": 0, "bucket": "hour", "series": [],
                            "sessionCount": 0, "agents": [], "models": [], "accounts": []}
                elif self.path.startswith("/v1/magpie/quotas"):
                    body = {"data": [
                        {"provider": "codex", "name": "Codex", "kind": "subscription",
                         "user": "k-account", "windows": [{"name": "7 days", "used": 33.0}]},
                        {"provider": "commandcode", "name": "CommandCode", "kind": "plan",
                         "user": "k-cc", "windows": [{"name": "Weekly", "used": 12.0}]},
                        {"provider": "opencode-go", "name": "OpenCode Go", "kind": "plan",
                         "user": "k-og", "windows": [{"name": "5 hours", "used": 5.0}]},
                    ]}
                else:
                    self.send_response(404); self.end_headers(); return
                raw = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        env = {
            **os.environ,
            "OPENCODE_DB": str(self.dir / "missing-oc.db"),
            "HERMES_STATE_DB": str(self.dir / "missing-hermes.db"),
            "HERMES_AUTH_PATH": str(self.dir / "missing-auth.json"),
            "CLAUDE_JSON": str(self.dir / "missing-claude.json"),
            "CLAUDE_CREDENTIALS": str(self.dir / "missing-creds.json"),
            "ANTHROPIC_USAGE_DISABLE": "1", "CODEX_USAGE_DISABLE": "1", "AGY_USAGE_DISABLE": "1",
            "ANTHROPIC_CACHE_FILE": str(self.dir / "a.json"),
            "CODEX_CACHE_FILE": str(self.dir / "c.json"),
            "MAGPIE_GATEWAY": f"http://127.0.0.1:{srv.server_address[1]}",
            "KAIUSAGE_CLAUDE_PROJECTS_DIR": str(self.dir / "missing-claude-projects"),
            "KAIUSAGE_CODEX_SESSIONS_DIR": str(self.dir / "missing-codex-sessions"),
            "AIUSAGE_LOCAL_HOST": "node-c",
        }
        done = subprocess.run(
            [sys.executable, str(SCRIPT), "--json", "--period", "today", "--now", str(self.now.timestamp())],
            capture_output=True, text=True, timeout=20, env=env,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        snap = json.loads(done.stdout)
        self.assertEqual(snap["usage"]["calls"], 77)
        providers = {q["provider"] for q in snap["quotas"]}
        self.assertEqual(providers, {"codex", "commandcode", "opencode-go"})
        self.assertEqual(len(snap["groups"]), 3)
        self.assertEqual(snap["notes"], [])

    def test_local_mode_falls_back_to_bundled_tracker_when_bin_default(self):
        spec = importlib.util.spec_from_file_location("live_snapshot_test", ROOT / "scripts" / "live_snapshot.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        profile = mod.load_profile({"KAIUSAGE_MODE": "local"}, str(self.dir / "missing.env"))
        resolved = mod.resolve_local_bin(profile)
        self.assertTrue(resolved.endswith("scripts/local_aiusage.py"), resolved)
        self.assertTrue(os.access(resolved, os.X_OK))

    def test_codex_quota_uses_local_token_with_host_label(self):
        import http.server
        import threading

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                body = {"plan_type": "pro", "email": "codex@local.test", "rate_limit": {
                    "primary_window": {"used_percent": 21, "limit_window_seconds": 18000,
                                       "reset_at": 1798840000},
                    "secondary_window": None,
                }}
                raw = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        env = {
            **os.environ,
            "OPENCODE_DB": str(self.dir / "missing-oc.db"),
            "HERMES_STATE_DB": str(self.dir / "missing-hermes.db"),
            "HERMES_AUTH_PATH": str(self.auth),
            "CLAUDE_JSON": str(self.dir / "missing-claude.json"),
            "CLAUDE_CREDENTIALS": str(self.dir / "missing-creds.json"),
            "ANTHROPIC_USAGE_DISABLE": "1",
            "AGY_USAGE_DISABLE": "1",
            "CODEX_USAGE_URL": f"http://127.0.0.1:{srv.server_address[1]}/usage",
            "CODEX_CACHE_FILE": str(self.dir / "codex-cache.json"),
            "MAGPIE_GATEWAY": "http://127.0.0.1:1",
            "AIUSAGE_LOCAL_HOST": "node-d",
        }
        done = subprocess.run(
            [sys.executable, str(SCRIPT), "--json", "--period", "today", "--now", str(self.now.timestamp())],
            capture_output=True, text=True, timeout=20, env=env,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        snap = json.loads(done.stdout)
        quotas = [q for q in snap["quotas"] if q["provider"] == "codex"]
        self.assertEqual(len(quotas), 1)
        self.assertEqual(quotas[0]["user"], "node-d/codex/a1b2c3d4")
        self.assertEqual(quotas[0]["plan"], "pro")
        self.assertEqual([w["name"] for w in quotas[0]["windows"]], ["5 hours"])
        self.assertEqual(quotas[0]["windows"][0]["used"], 21.0)
        self.assertTrue(any("Codex node-d/codex/a1b2c3d4" == g["label"] for g in snap["groups"]))

    def test_local_agy_quota_is_parsed_and_host_prefixed(self):
        fake = self.dir / "agy"
        payload = {
            "status": "SUCCESS",
            "command": {"name": "usage", "data": {"groups": [{
                "name": "Gemini Models",
                "buckets": [
                    {"id": "gemini-weekly", "name": "Weekly Limit Remaining", "window": "weekly",
                     "remaining_fraction": 0.9741135, "reset_time": "2027-01-08T01:06:38Z"},
                    {"id": "gemini-5h", "name": "Five Hour Limit Remaining", "window": "5h",
                     "remaining_fraction": 0.9260036, "reset_time": "2027-01-02T00:51:33Z"},
                ],
            }]}},
        }
        fake.write_text("#!/bin/sh\nprintf '%s' '" + json.dumps(payload).replace("'", "'\\''") + "'\n", encoding="utf-8")
        fake.chmod(0o755)
        scope = self.dir / "credential-user-scope"
        scope.write_text("u-test-scope\n", encoding="utf-8")
        env = {
            **os.environ,
            "OPENCODE_DB": str(self.dir / "missing-oc.db"),
            "HERMES_STATE_DB": str(self.dir / "missing-hermes.db"),
            "HERMES_AUTH_PATH": str(self.dir / "missing-auth.json"),
            "CLAUDE_JSON": str(self.dir / "missing-claude.json"),
            "CLAUDE_CREDENTIALS": str(self.dir / "missing-creds.json"),
            "ANTHROPIC_USAGE_DISABLE": "1", "CODEX_USAGE_DISABLE": "1",
            "ANTHROPIC_CACHE_FILE": str(self.dir / "a.json"),
            "CODEX_CACHE_FILE": str(self.dir / "c.json"),
            "AGY_BIN": str(fake),
            "AGY_SCOPE_FILE": str(scope),
            "AGY_CACHE_FILE": str(self.dir / "agy-cache.json"),
            "MAGPIE_GATEWAY": "http://127.0.0.1:1",
            "AIUSAGE_LOCAL_HOST": "node-f",
        }
        done = subprocess.run(
            [sys.executable, str(SCRIPT), "--json", "--period", "today", "--now", str(self.now.timestamp())],
            capture_output=True, text=True, timeout=20, env=env,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        snap = json.loads(done.stdout)
        agy = [q for q in snap["quotas"] if q["provider"] == "agy"]
        self.assertEqual(len(agy), 1)
        self.assertEqual(agy[0]["user"], "node-f/agy/u-test-scope")
        self.assertEqual([w["name"] for w in agy[0]["windows"]], ["7 days", "5 hours"])
        self.assertAlmostEqual(agy[0]["windows"][0]["used"], 2.58865, places=3)
        self.assertAlmostEqual(agy[0]["windows"][1]["used"], 7.39964, places=3)
        self.assertEqual(agy[0]["windows"][0]["resetsAt"], "2027-01-08T01:06:38Z")
        self.assertTrue(any(g["label"] == "agy Gemini Models node-f/agy/u-test-scope" for g in snap["groups"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
