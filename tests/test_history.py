#!/usr/bin/env python3
"""History archive, protocol and retention checks (no network)."""
from __future__ import annotations

import fcntl
import importlib.util
import json
import os
import pty
import select
import stat
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_module():
    spec = importlib.util.spec_from_file_location("live_snapshot_history", ROOT / "scripts" / "live_snapshot.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ls = load_module()


def fixture_payload(captured_at: str = "2026-12-25T08:07:58Z", source: str = "test-tracker") -> dict:
    return {
        "captured_at": captured_at,
        "source_host": source,
        "periods": ls.fetch_fixture_dict(ROOT / "data"),
    }


class HistoryArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def profile(self, **overrides):
        values = {
            "KAIUSAGE_MODE": "local",
            "KAIUSAGE_SOURCE_LABEL": "test-tracker",
            "KAIUSAGE_HISTORY_ENABLED": "1",
            "KAIUSAGE_HISTORY_DIR": str(self.dir / "history"),
        }
        values.update(overrides)
        return ls.load_profile(values, str(self.dir / "missing.env"))

    def test_history_defaults_are_off_and_validated(self):
        p = ls.load_profile({}, str(self.dir / "missing.env"))
        self.assertFalse(p.history_enabled)
        self.assertEqual(p.history_retention_days, 90)
        self.assertEqual(ls.history_dir_for(p).name, "kaiusage-tracker")
        with self.assertRaises(ValueError):
            ls.load_profile({"KAIUSAGE_HISTORY_ENABLED": "maybe"}, str(self.dir / "x.env"))
        with self.assertRaises(ValueError):
            ls.load_profile({"KAIUSAGE_HISTORY_RETENTION_DAYS": "forever"}, str(self.dir / "x.env"))
        with self.assertRaises(ValueError):
            ls.load_profile({"KAIUSAGE_HISTORY_RETENTION_DAYS": "0"}, str(self.dir / "x.env"))

    def test_append_is_private_projected_and_deduplicated(self):
        profile = self.profile()
        path = ls.append_history(profile, fixture_payload())
        self.assertIsNotNone(path)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        records, corrupt = ls._read_records(path)
        self.assertEqual((len(records), corrupt), (1, 0))
        record = records[0]
        self.assertEqual(record["schema_version"], 1)
        self.assertEqual(set(record["periods"]), {"today", "week", "month", "all"})
        self.assertEqual(len(record["periods"]["month"]["series"]), 30)
        self.assertEqual(record["periods"]["month"]["totals"]["calls"], 80351)
        holds = [q for q in record["quotas"] if q.get("holds_since")]
        self.assertTrue(any(q["name"] == "Codex" and q["window"] == "7 days" for q in holds))
        # Same captured_at dedupes by capture identity, not by line count.
        ls.append_history(profile, fixture_payload())
        summary = ls.history_payload(profile, now=ls._iso_epoch("2026-12-25T09:00:00Z"))
        self.assertEqual(summary["captures"], 1)
        self.assertEqual(summary["days"], 30)
        self.assertEqual(summary["series"][-1]["time"], "2026-12-25")

    def test_daily_merge_survives_gaps_and_corrupt_lines(self):
        profile = self.profile()
        base = fixture_payload("2026-12-20T08:00:00Z", "test-tracker")
        # Trim the month series to one point on the 20th for record 1.
        base["periods"]["month"]["usage"]["series"] = [
            {"label": "Dec 20", "time": "2026-12-20T00:00:00-08:00", "calls": 100, "cost": 1.0}
        ]
        base["periods"]["week"]["usage"]["series"] = []
        base["periods"]["all"]["usage"]["series"] = []
        later = fixture_payload("2026-12-25T08:00:00Z", "test-tracker")
        later["periods"]["month"]["usage"]["series"] = [
            {"label": "Dec 25", "time": "2026-12-25T00:00:00-08:00", "calls": 200, "cost": 2.0}
        ]
        later["periods"]["week"]["usage"]["series"] = []
        later["periods"]["all"]["usage"]["series"] = []
        ls.append_history(profile, base, now=ls._iso_epoch("2026-12-20T09:00:00Z"))
        ls.append_history(profile, later, now=ls._iso_epoch("2026-12-25T09:00:00Z"))
        path = ls.history_dir_for(profile) / "history.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write("{not json\n")
        summary = ls.history_payload(profile, now=ls._iso_epoch("2026-12-25T09:00:00Z"))
        self.assertEqual(summary["skipped_lines"], 1)
        self.assertEqual(summary["captures"], 2)
        self.assertEqual(summary["days"], 2)
        by_date = {p["time"]: p for p in summary["series"]}
        self.assertTrue(by_date["2026-12-20"]["present"])
        self.assertFalse(by_date["2026-12-21"]["present"])
        self.assertFalse(by_date["2026-12-24"]["present"])
        self.assertTrue(by_date["2026-12-25"]["present"])
        self.assertEqual(by_date["2026-12-25"]["calls"], 200)

    def test_retention_prunes_old_records_atomically(self):
        profile = self.profile(KAIUSAGE_HISTORY_RETENTION_DAYS="30")
        old = fixture_payload("2020-01-01T00:00:00Z")
        new = fixture_payload("2026-12-25T08:00:00Z")
        now = ls._iso_epoch("2026-12-25T09:00:00Z")
        path = ls.history_dir_for(profile) / "history.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(ls.history_record(old), separators=(",", ":")) + "\n" +
            json.dumps(ls.history_record(new), separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
        os.chmod(path, 0o600)
        kept, dropped = ls.compact_history_file(path, 30, now=now)
        self.assertEqual((kept, dropped), (1, 1))
        summary = ls.history_payload(profile, now=now)
        self.assertEqual(summary["captures"], 1)
        self.assertEqual(summary["first_captured_at"], "2026-12-25T08:00:00Z")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_fixture_and_offline_never_write_history(self):
        for mode in ("fixture", "offline"):
            profile = self.profile(
                KAIUSAGE_MODE=mode,
                KAIUSAGE_HISTORY_DIR=str(self.dir / f"h-{mode}"),
                KAIUSAGE_FIXTURE_DIR=str(ROOT / "data"),
            )
            self.assertIsNone(ls.append_history(profile, fixture_payload()))
            self.assertFalse((self.dir / f"h-{mode}").exists())

    def test_clear_removes_only_local_archive(self):
        profile = self.profile()
        ls.append_history(profile, fixture_payload())
        hdir = ls.history_dir_for(profile)
        self.assertTrue((hdir / "history.jsonl").exists())
        removed = ls.clear_history(profile)
        self.assertTrue(removed["removed"] >= 1)
        self.assertFalse((hdir / "history.jsonl").exists())
        self.assertFalse(hdir.exists())


class HistoryCliAndProtocolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_cli_history_disabled_and_clear(self):
        cfg = self.dir / "kaiusage.env"
        cfg.write_text(
            "KAIUSAGE_MODE='fixture'\n"
            f"KAIUSAGE_FIXTURE_DIR='{ROOT / 'data'}'\n"
            "KAIUSAGE_SOURCE_LABEL='test'\n"
            f"KAIUSAGE_HISTORY_DIR='{self.dir / 'hist'}'\n",
            encoding="utf-8",
        )
        done = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "live_snapshot.py"), "--history", "--config", str(cfg)],
            capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("history: disabled", done.stdout)
        target = self.dir / "hist"
        target.mkdir()
        (target / "history.jsonl").write_text("x\n")
        cleared = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "live_snapshot.py"), "--history-clear", "--force", "--config", str(cfg)],
            capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(cleared.returncode, 0, cleared.stderr)
        self.assertIn("history cleared", cleared.stdout)
        self.assertFalse((target / "history.jsonl").exists())

    def test_serve_answers_history_command_with_framed_payload(self):
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "scripts" / "live_snapshot.py"), "--fixture", str(ROOT / "data"), "--serve"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

        def frame():
            line = proc.stdout.readline()
            assert line.strip() == "@@KAI_BEGIN@@"
            body = []
            while True:
                line = proc.stdout.readline()
                if line.strip() == "@@KAI_END@@":
                    break
                body.append(line)
            return json.loads("".join(body))

        try:
            live = frame()
            self.assertIn("periods", live)
            proc.stdin.write("history\n")
            proc.stdin.flush()
            hist = frame()
            self.assertEqual(hist["kind"], "history")
            self.assertIn("enabled", hist)
            self.assertIn("series", hist)
            proc.stdin.write("refresh\n")
            proc.stdin.flush()
            self.assertIn("periods", frame())
        finally:
            proc.stdin.close()
            proc.wait(timeout=5)
            proc.stdout.close()
            proc.stderr.close()


class HistoryLiveArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def make_stub(self) -> Path:
        stub = self.dir / "aiusage"
        stub.write_text(
            "#!/bin/sh\n"
            "case \"$3\" in\n"
            f"  today) p='{ROOT / 'data' / 'today.json'}' ;;\n"
            f"  7d) p='{ROOT / 'data' / 'week.json'}' ;;\n"
            f"  30d) p='{ROOT / 'data' / 'month.json'}' ;;\n"
            f"  all) p='{ROOT / 'data' / 'all.json'}' ;;\n"
            "esac\n"
            "cat \"$p\"\n"
        )
        stub.chmod(0o755)
        return stub

    def test_local_serve_archives_and_serves_history(self):
        stub = self.make_stub()
        cfg = self.dir / "kaiusage.env"
        hist_dir = self.dir / "hist"
        cfg.write_text(
            "KAIUSAGE_MODE='local'\n"
            f"KAIUSAGE_LOCAL_BIN='{stub}'\n"
            "KAIUSAGE_SOURCE_LABEL='local-test'\n"
            "KAIUSAGE_HISTORY_ENABLED='1'\n"
            f"KAIUSAGE_HISTORY_DIR='{hist_dir}'\n",
            encoding="utf-8",
        )
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "scripts" / "live_snapshot.py"), "--serve", "--config", str(cfg)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

        def frame():
            assert proc.stdout.readline().strip() == "@@KAI_BEGIN@@"
            body = []
            while True:
                line = proc.stdout.readline()
                if line.strip() == "@@KAI_END@@":
                    break
                body.append(line)
            return json.loads("".join(body))

        try:
            live = frame()
            self.assertEqual(live["source_host"], "local-test")
            proc.stdin.write("history\n")
            proc.stdin.flush()
            hist = frame()
            self.assertTrue(hist["enabled"])
            self.assertEqual(hist["captures"], 1)
            self.assertEqual(hist["days"], 30)
            self.assertGreaterEqual(len(hist["series"]), 30)
        finally:
            proc.stdin.close()
            proc.wait(timeout=5)
            proc.stdout.close()
            proc.stderr.close()


class HistoryPtyTests(unittest.TestCase):
    """Live PTY: History tab loads on demand and auto-refresh refetches."""

    def setUp(self):
        try:
            import pyte  # noqa: F401
        except ImportError:
            self.skipTest("pyte not installed")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_history_tab_and_auto_refresh_over_pty(self):
        import pyte

        count = self.dir / "calls.log"
        stub = self.dir / "aiusage"
        stub.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$3\" >> '{count}'\n"
            "case \"$3\" in\n"
            f"  today) p='{ROOT / 'data' / 'today.json'}' ;;\n"
            f"  7d) p='{ROOT / 'data' / 'week.json'}' ;;\n"
            f"  30d) p='{ROOT / 'data' / 'month.json'}' ;;\n"
            f"  all) p='{ROOT / 'data' / 'all.json'}' ;;\n"
            "esac\n"
            "cat \"$p\"\n"
        )
        stub.chmod(0o755)
        cfg = self.dir / "kaiusage.env"
        cfg.write_text(
            "KAIUSAGE_MODE='local'\n"
            f"KAIUSAGE_LOCAL_BIN='{stub}'\n"
            "KAIUSAGE_SOURCE_LABEL='local-test'\n"
            "KAIUSAGE_HISTORY_ENABLED='1'\n"
            f"KAIUSAGE_HISTORY_DIR='{self.dir / 'hist'}'\n"
            "KAIUSAGE_AUTO_REFRESH_SECS='1'\n",
            encoding="utf-8",
        )
        rows, cols = 44, 160
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        env = {**os.environ, "TERM": "xterm-256color", "KAIUSAGE_CONFIG": str(cfg)}
        proc = subprocess.Popen(
            [str(ROOT / "kaiusage")], stdin=slave, stdout=slave, stderr=slave,
            cwd=ROOT, env=env, close_fds=True,
        )
        os.close(slave)
        screen = pyte.Screen(cols, rows)
        stream = pyte.ByteStream(screen)

        def pump(seconds: float) -> None:
            end = time.time() + seconds
            while time.time() < end:
                ready, _, _ = select.select([master], [], [], 0.05)
                if not ready:
                    continue
                try:
                    chunk = os.read(master, 65536)
                except OSError:
                    return
                if not chunk:
                    return
                stream.feed(chunk)

        def text() -> str:
            return "\n".join(screen.display)

        def wait_for(needle: str, timeout: float = 12.0) -> bool:
            end = time.time() + timeout
            while time.time() < end:
                pump(0.15)
                if needle in text():
                    return True
            return False

        try:
            self.assertTrue(wait_for("● LIVE", 15), text()[:500])
            os.write(master, b"5")
            self.assertTrue(wait_for("ARCHIVED DAILY USAGE", 8), text()[:1200])
            self.assertIn("CAPTURES", text())
            # Auto-refresh should fetch another four periods while the tab stays open.
            deadline = time.time() + 6
            lines = 0
            while time.time() < deadline:
                pump(0.2)
                if count.exists():
                    lines = len([x for x in count.read_text().splitlines() if x])
                if lines >= 8:
                    break
            self.assertGreaterEqual(lines, 8)
            self.assertTrue(wait_for("● LIVE", 5), text()[:500])
        finally:
            try:
                os.write(master, b"q")
                pump(0.4)
            except OSError:
                pass
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(timeout=3)
            os.close(master)


if __name__ == "__main__":
    unittest.main(verbosity=2)
