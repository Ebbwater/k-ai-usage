#!/usr/bin/env python3
"""Portable filesystem/process helpers shared by kaiusage's Python helpers.

Only the standard library is used. POSIX permission bits and flock are applied
where the platform supports them; on Windows the same operations degrade to
best-effort/no-op instead of failing imports or crashing the tracker.
"""
from __future__ import annotations

import contextlib
import os
import stat
import subprocess
import sys
from pathlib import Path

IS_WINDOWS = os.name == "nt" or sys.platform.startswith("win")
_PATH_SEP = "\\" if IS_WINDOWS else "/"


def has_path_sep(value: str) -> bool:
    """True when *value* contains a POSIX or Windows path separator."""
    return "/" in value or "\\" in value


def is_executable_file(path: str | Path) -> bool:
    """Best-effort executable check (``os.access(..., X_OK)`` is a no-op on Windows).

    ``.py`` helpers are runnable via the interpreter even without the POSIX
    execute bit, so existence is enough for them.
    """
    try:
        p = Path(path)
        if not p.is_file():
            return False
        suffix = p.suffix.lower()
        if suffix == ".py":
            return True
        if IS_WINDOWS:
            return suffix in {".exe", ".cmd", ".bat", ".com"}
        return os.access(p, os.X_OK)
    except OSError:
        return False


def public_chmod(path: str | Path, mode: int) -> None:
    """Apply *mode* on POSIX; never raise (Windows ignores POSIX bits)."""
    if IS_WINDOWS:
        return
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def public_fchmod(fd: int, mode: int) -> None:
    if IS_WINDOWS:
        return
    try:
        os.fchmod(fd, mode)
    except (AttributeError, OSError):
        pass


def lock_file(fd: int) -> None:
    """Exclusive advisory lock; no-op off POSIX."""
    if IS_WINDOWS:
        return
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_EX)


def unlock_file(fd: int) -> None:
    if IS_WINDOWS:
        return
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


@contextlib.contextmanager
def file_lock(path: Path, private_mode: int = 0o600):
    """Hold an exclusive advisory lock on *path*, creating it if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    public_chmod(path.parent, 0o700)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, private_mode)
    public_chmod(path, private_mode)
    try:
        lock_file(fd)
        yield fd
    finally:
        unlock_file(fd)
        os.close(fd)


def private_file_mode(path: Path) -> int | None:
    """Return permission bits where they are meaningful, else ``None``."""
    if IS_WINDOWS:
        return None
    try:
        return stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return None


def user_config_dir() -> Path:
    """Platform config root (``~/.config`` on POSIX, ``%APPDATA%`` on Windows)."""
    if IS_WINDOWS:
        appdata = os.environ.get("APPDATA", "").strip()
        if appdata:
            return Path(appdata)
        return Path.home() / "AppData" / "Roaming"
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return Path(xdg).expanduser() if xdg else Path.home() / ".config"


def user_data_dir() -> Path:
    """Platform data root (``~/.local/share`` on POSIX, ``%LOCALAPPDATA%`` on Windows)."""
    if IS_WINDOWS:
        local = os.environ.get("LOCALAPPDATA", "").strip()
        if local:
            return Path(local)
        return Path.home() / "AppData" / "Local"
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    return Path(xdg).expanduser() if xdg else Path.home() / ".local" / "share"


def user_cache_dir() -> Path:
    """Platform cache root (``~/.cache`` on POSIX, ``%LOCALAPPDATA%\\kaiusage\\cache`` pattern bases)."""
    if IS_WINDOWS:
        local = os.environ.get("LOCALAPPDATA", "").strip()
        if local:
            return Path(local)
        return Path.home() / "AppData" / "Local"
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    return Path(xdg).expanduser() if xdg else Path.home() / ".cache"


def python_executable() -> str:
    """Python interpreter for helper subprocesses (honours ``KAIUSAGE_PYTHON``)."""
    explicit = os.environ.get("KAIUSAGE_PYTHON", "").strip()
    if explicit:
        return explicit
    return sys.executable or "python3"


def run_command(cmd: list[str], *, timeout: int) -> str:
    """Run *cmd* capturing combined diagnostics; raise with a readable tail."""
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip().splitlines()
        tail = " | ".join(detail[-3:]) if detail else "no diagnostic output"
        raise RuntimeError(f"{cmd[0]} failed ({done.returncode}): {tail[:300]}")
    return done.stdout
