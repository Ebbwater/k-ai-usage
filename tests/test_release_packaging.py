#!/usr/bin/env python3
"""Release-packaging checks: make_dist targets, installer contents, workflow."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_make_dist():
    spec = importlib.util.spec_from_file_location("make_dist", ROOT / "tools" / "make_dist.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


md = load_make_dist()


class MakeDistLabelTests(unittest.TestCase):
    def test_triple_to_label_mapping(self):
        cases = {
            "x86_64-unknown-linux-gnu": "linux-x86_64",
            "aarch64-unknown-linux-gnu": "linux-arm64",
            "x86_64-unknown-linux-musl": "linux-x86_64-musl",
            "aarch64-unknown-linux-musl": "linux-arm64-musl",
            "x86_64-apple-darwin": "darwin-x86_64",
            "aarch64-apple-darwin": "darwin-arm64",
            "x86_64-pc-windows-msvc": "windows-x86_64",
        }
        for triple, label in cases.items():
            self.assertEqual(md.target_label(triple), label, triple)

    def test_binary_names(self):
        self.assertEqual(md.binary_name("linux-x86_64"), "kaiusage")
        self.assertEqual(md.binary_name("windows-x86_64"), "kaiusage.exe")

    def test_detect_target_shape(self):
        target = md.detect_target()
        self.assertIn(target, md.TARGET_LABELS)


class PackageContentsTests(unittest.TestCase):
    def _package(self, target: str) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="kaiusage-pkg-test-"))
        label = md.target_label(target)
        binary = tmp / ("kaiusage.exe" if label.startswith("windows-") else "kaiusage")
        binary.write_bytes(b"fake-binary")
        out = tmp / "dist"
        done = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "make_dist.py"),
             "--version", "9.9.9", "--target", target, "--binary", str(binary), "--out", str(out)],
            capture_output=True, text=True, timeout=60, cwd=ROOT,
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        archives = [p for p in sorted(out.glob(f"kaiusage-9.9.9-{label}.*")) if not str(p).endswith(".sha256")]
        self.assertEqual(len(archives), 1, list(out.iterdir()))
        return archives[0]

    def test_linux_archive_is_complete(self):
        archive = self._package("x86_64-unknown-linux-gnu")
        self.assertTrue(str(archive).endswith(".tar.gz"))
        with tarfile.open(archive) as tar:
            names = tar.getnames()
        top = "kaiusage-9.9.9-linux-x86_64"
        for need in (
            "install.sh", "kaiusage", f"bin/kaiusage",
            "scripts/live_snapshot.py", "scripts/local_aiusage.py",
            "scripts/fit_prices.py", "scripts/portable.py", "scripts/prices.json",
        ):
            self.assertTrue(any(n.endswith("/" + need) or n == f"{top}/{need}" for n in names), need)

    def test_windows_archive_is_zip_with_ps1(self):
        archive = self._package("x86_64-pc-windows-msvc")
        self.assertTrue(str(archive).endswith(".zip"))
        with zipfile.ZipFile(archive) as zf:
            names = zf.namelist()
        for need in ("install.ps1", "kaiusage.cmd", "bin/kaiusage.exe", "scripts/prices.json"):
            self.assertTrue(any(n.endswith("/" + need) for n in names), need)
        self.assertFalse(any(n.endswith("/install.sh") for n in names))


class InstallerAndWorkflowTests(unittest.TestCase):
    def test_installer_copies_pricing_files(self):
        text = (ROOT / "install.sh").read_text(encoding="utf-8")
        for needle in ("fit_prices.py", "portable.py", "prices.json"):
            self.assertIn(needle, text)
        self.assertIn("shasum", text, "macOS checksum fallback must exist")
        self.assertIn("musl", text)
        self.assertIn("unsupported operating system", text)

    def test_windows_installer_exists(self):
        ps1 = (ROOT / "install.ps1").read_text(encoding="utf-8")
        for needle in ("kaiusage.exe", "KAIUSAGE_PYTHON", "APPDATA", "LOCALAPPDATA"):
            self.assertIn(needle, ps1)
        self.assertTrue((ROOT / "kaiusage.cmd").exists())

    def test_release_workflow_covers_matrix(self):
        workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        for needle in (
            "x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu",
            "x86_64-unknown-linux-musl", "aarch64-unknown-linux-musl",
            "x86_64-apple-darwin", "aarch64-apple-darwin",
            "x86_64-pc-windows-msvc", "make_dist.py", "BLOOD_VERSION",
        ):
            self.assertIn(needle, workflow)


if __name__ == "__main__":
    unittest.main(verbosity=2)
