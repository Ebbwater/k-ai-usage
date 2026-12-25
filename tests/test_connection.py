#!/usr/bin/env python3
"""Standardization checks: profiles, remote-command quoting, wrappers, installer, Herdr pin.

    python3 tests/test_connection.py

Everything runs against temp directories and stub binaries except the
optional `--check`-style Herdr read, which is skipped when `herdr` is absent.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_module():
    spec = importlib.util.spec_from_file_location("live_snapshot", ROOT / "scripts" / "live_snapshot.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ls = load_module()


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self._saved_env = {k: os.environ.get(k) for k in list(os.environ) if k.startswith("KAIUSAGE_")}
        for key in list(self._saved_env):
            os.environ.pop(key, None)
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        for key in list(os.environ):
            if key.startswith("KAIUSAGE_") and key not in self._saved_env:
                os.environ.pop(key, None)
        for key, value in self._saved_env.items():
            if value is not None:
                os.environ[key] = value

    def write_config(self, text: str) -> Path:
        path = self.dir / "kaiusage.env"
        path.write_text(text)
        return path

    def test_config_parsing_and_precedence(self):
        cfg = self.write_config(
            "# comment\n"
            "export KAIUSAGE_MODE=ssh\n"
            "KAIUSAGE_SSH_TARGET='alice@example.com'\n"
            'KAIUSAGE_SOURCE_LABEL="My Tracker #1"\n'
            "KAIUSAGE_REMOTE_BIN=/opt/aiusage/bin\n"
            "KAIUSAGE_CONNECT_TIMEOUT=9 # seconds\n"
            "NOT_A_KEY=nope\n"
        )
        os.environ["KAIUSAGE_SSH_TARGET"] = "bob@env.example.com"
        profile = ls.load_profile({"KAIUSAGE_SOURCE_LABEL": "cli-label"}, str(cfg))
        self.assertEqual(profile.mode, "ssh")
        self.assertEqual(profile.ssh_target, "bob@env.example.com")  # env beats config
        self.assertEqual(profile.source_label, "cli-label")          # CLI beats config
        self.assertEqual(profile.remote_bin, "/opt/aiusage/bin")     # config value
        self.assertEqual(profile.connect_timeout, 9)
        self.assertEqual(profile.sources["KAIUSAGE_SSH_TARGET"], "env")
        self.assertEqual(profile.sources["KAIUSAGE_SOURCE_LABEL"], "cli")
        self.assertEqual(profile.sources["KAIUSAGE_REMOTE_BIN"], "config")
        self.assertEqual(ls.derive_source_label(profile), "cli-label")

    def test_defaults_are_generic_not_personal(self):
        profile = ls.load_profile({}, str(self.dir / "missing.env"))
        self.assertEqual(profile.mode, "ssh")
        self.assertEqual(profile.ssh_target, "kaiusage-tracker")
        self.assertEqual(ls.derive_source_label(profile), "kaiusage-tracker")
        self.assertEqual(profile.sources["KAIUSAGE_SSH_TARGET"], "default")

    def test_label_derivation_for_user_host_and_ip(self):
        by_ip = ls.load_profile({"KAIUSAGE_SSH_TARGET": "alice@192.0.2.10"}, str(self.dir / "x.env"))
        self.assertEqual(ls.derive_source_label(by_ip), "remote-host")
        by_host = ls.load_profile({"KAIUSAGE_SSH_TARGET": "alice@mail.example.com"}, str(self.dir / "x.env"))
        self.assertEqual(ls.derive_source_label(by_host), "mail")

    def test_invalid_profile_values_are_rejected(self):
        with self.assertRaises(ValueError):
            ls.load_profile({"KAIUSAGE_MODE": "bogus"}, str(self.dir / "x.env"))
        with self.assertRaises(ValueError):
            ls.load_profile({"KAIUSAGE_CONNECT_TIMEOUT": "soon"}, str(self.dir / "x.env"))
        with self.assertRaises(ValueError):
            ls.load_profile({"KAIUSAGE_REMOTE_COMMAND": "kaiusage-source; rm -rf /"}, str(self.dir / "x.env"))

    def test_remote_bin_command_quoting_and_tilde(self):
        profile = ls.load_profile({"KAIUSAGE_REMOTE_BIN": "~/my tools/aiusage"}, str(self.dir / "x.env"))
        cmd = ls.build_remote_command(profile)
        self.assertIn('"$HOME"/', cmd)
        self.assertIn("'my tools/aiusage'", cmd)
        self.assertIn('@@KAIUSAGE:today@@', cmd)
        forced = ls.load_profile({"KAIUSAGE_REMOTE_COMMAND": "kaiusage-source"}, str(self.dir / "x.env"))
        self.assertEqual(ls.build_remote_command(forced), "kaiusage-source")
        argv = ls.ssh_argv(forced)
        self.assertIn("kaiusage-tracker", argv)
        self.assertEqual(argv[-1], "kaiusage-source")

    def test_ssh_argv_key_and_port(self):
        profile = ls.load_profile(
            {"KAIUSAGE_SSH_TARGET": "alice@host.example", "KAIUSAGE_SSH_KEY": "~/.ssh/id_test", "KAIUSAGE_SSH_PORT": "2222"},
            str(self.dir / "x.env"),
        )
        argv = ls.ssh_argv(profile)
        self.assertIn("-i", argv)
        self.assertIn("-p", argv)
        self.assertIn("2222", argv)
        self.assertIn("alice@host.example", argv)


class WrapperAndDoctorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def make_stub_aiusage(self) -> Path:
        stub = self.dir / "bin" / "aiusage"
        stub.parent.mkdir(parents=True)
        stub.write_text(
            "#!/bin/sh\n"
            "period=$3\n"
            "printf '{\"usage\":{\"period\":\"%s\",\"calls\":7},\"stub\":true}\\n' \"$period\"\n"
        )
        stub.chmod(0o755)
        return stub

    def test_source_wrapper_emits_all_periods(self):
        stub = self.make_stub_aiusage()
        env = {**os.environ, "KAIUSAGE_SOURCE_BIN": str(stub)}
        done = subprocess.run([str(ROOT / "scripts" / "kaiusage-source")], capture_output=True, text=True, timeout=20, env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        for key in ("today", "week", "month", "all"):
            self.assertIn(f"@@KAIUSAGE:{key}@@", done.stdout)
        body = done.stdout.split("@@KAIUSAGE:month@@")[1].split("@@KAIUSAGE:")[0].strip()
        self.assertEqual(json.loads(body)["usage"]["period"], "30d")

    def test_doctor_fixture_and_json(self):
        done = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "live_snapshot.py"), "--doctor", "--fixture", str(ROOT / "data")],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("PASS", done.stdout)
        as_json = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "live_snapshot.py"), "--doctor-json", "--fixture", str(ROOT / "data")],
            capture_output=True, text=True, timeout=30,
        )
        report = json.loads(as_json.stdout)
        self.assertTrue(report["ok"])
        self.assertEqual(report["profile"]["mode"], "fixture")

    def test_print_config_is_machine_readable(self):
        cfg = self.dir / "kaiusage.env"
        cfg.write_text("KAIUSAGE_MODE=local\nKAIUSAGE_SOURCE_LABEL=lab\n")
        done = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "live_snapshot.py"), "--print-config", "--config", str(cfg)],
            capture_output=True, text=True, timeout=20,
            env={k: v for k, v in os.environ.items() if not k.startswith("KAIUSAGE_")},
        )
        profile = json.loads(done.stdout)
        self.assertEqual(profile["mode"], "local")
        self.assertEqual(profile["source_label"], "lab")


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_install_into_temp_prefix_and_launch_from_elsewhere(self):
        prefix = self.dir / "install"
        bin_dir = self.dir / "bin"
        config = self.dir / "kaiusage.env"
        done = subprocess.run(
            [
                str(ROOT / "install.sh"),
                "--prefix", str(prefix),
                "--bin-dir", str(bin_dir),
                "--config", str(config),
                "--mode", "fixture",
                "--label", "test-tracker",
            ],
            capture_output=True, text=True, timeout=60, cwd=ROOT,
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue((prefix / "bin" / "kaiusage").exists())
        self.assertTrue((bin_dir / "kaiusage").is_symlink())
        self.assertIn("KAIUSAGE_MODE='fixture'", config.read_text())
        self.assertIn("KAIUSAGE_SOURCE_LABEL='test-tracker'", config.read_text())
        # Linked command works from an unrelated cwd and resolves its install root.
        env = {**os.environ, "KAIUSAGE_CONFIG": str(config)}
        env.pop("KAIUSAGE_HOME", None)
        plain = subprocess.run(
            [str(bin_dir / "kaiusage"), "--plain", "--width", "160", "--height", "44"],
            capture_output=True, text=True, timeout=30, cwd=self.dir, env=env,
        )
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.assertEqual(len(plain.stdout.splitlines()), 44)
        self.assertIn("test-tracker", plain.stdout)

    def test_installer_refuses_unknown_mode(self):
        done = subprocess.run(
            [str(ROOT / "install.sh"), "--mode", "bogus", "--prefix", str(self.dir / "p"), "--bin-dir", str(self.dir / "b")],
            capture_output=True, text=True, timeout=30, cwd=ROOT,
        )
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("mode must be", done.stdout + done.stderr)


class HerdrIntegrationTests(unittest.TestCase):
    def test_plugin_manifest_and_scripts(self):
        plugin_dir = ROOT / "integrations" / "herdr"
        manifest = tomllib.loads((plugin_dir / "herdr-plugin.toml").read_text())
        self.assertEqual(manifest["id"], "kaiusage.pane")
        self.assertTrue(any(a["id"] == "pin" for a in manifest["actions"]))
        self.assertTrue(os.access(plugin_dir / "run-kaiusage.sh", os.X_OK))
        self.assertTrue(os.access(plugin_dir / "ensure_pane.py", os.X_OK))

    def test_ensure_pane_dry_run_and_help(self):
        script = ROOT / "integrations" / "herdr" / "ensure_pane.py"
        help_done = subprocess.run([sys.executable, str(script), "--help"], capture_output=True, text=True, timeout=20)
        self.assertEqual(help_done.returncode, 0, help_done.stderr)
        self.assertIn("--dry-run", help_done.stdout)
        if shutil.which("herdr"):
            dry = subprocess.run([sys.executable, str(script), "--dry-run"], capture_output=True, text=True, timeout=30)
            # Dry-run reads live state; on a host without a server it may fail
            # honestly. When it succeeds it must not claim to have started anything.
            if dry.returncode == 0:
                self.assertNotIn("started", dry.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
