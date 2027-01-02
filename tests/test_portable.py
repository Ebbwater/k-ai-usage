#!/usr/bin/env python3
"""Portability checks for the shared Python helpers (no POSIX-only imports)."""
from __future__ import annotations

import importlib.util
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


portable = load("kaiusage_portable", ROOT / "scripts" / "portable.py")


class PortableTests(unittest.TestCase):
    def test_no_posix_only_module_imports_in_helpers(self):
        # fcntl/os.chmod etc. are fine behind portable.py guards, but the raw
        # POSIX modules must not be imported unconditionally at module scope.
        for rel in ("scripts/live_snapshot.py", "scripts/local_aiusage.py"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("import fcntl", text, rel)
            self.assertNotIn("fcntl.flock", text, rel)
            self.assertNotIn("os.fchmod", text, rel)

    def test_path_and_executable_helpers(self):
        self.assertTrue(portable.has_path_sep("a/b"))
        self.assertTrue(portable.has_path_sep(r"a\b"))
        self.assertFalse(portable.has_path_sep("kaiusage"))
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "tracker.py"
            script.write_text("x", encoding="utf-8")
            self.assertTrue(portable.is_executable_file(script))
            exe = Path(tmp) / "kaiusage.exe"
            exe.write_text("x", encoding="utf-8")
            if portable.IS_WINDOWS:
                self.assertTrue(portable.is_executable_file(exe))
            else:
                os.chmod(exe, 0o755)
                self.assertTrue(portable.is_executable_file(exe))

    def test_file_lock_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "sub" / ".lock"
            with portable.file_lock(lock, 0o600):
                self.assertTrue(lock.exists())
            if not portable.IS_WINDOWS:
                self.assertEqual(stat.S_IMODE(lock.stat().st_mode), 0o600)

    def test_python_executable_override(self):
        old = os.environ.get("KAIUSAGE_PYTHON")
        try:
            os.environ["KAIUSAGE_PYTHON"] = "/opt/py/bin/python3"
            self.assertEqual(portable.python_executable(), "/opt/py/bin/python3")
        finally:
            if old is None:
                os.environ.pop("KAIUSAGE_PYTHON", None)
            else:
                os.environ["KAIUSAGE_PYTHON"] = old


if __name__ == "__main__":
    unittest.main(verbosity=2)
