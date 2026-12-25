#!/usr/bin/env python3
"""Fetch a fresh aiusage snapshot and print one merged JSON document.

Connection profiles are standardized so the same dashboard can talk to a
tracker on this machine, over ordinary SSH, or through a restricted SSH key
whose forced command is the source-host wrapper.

    python3 scripts/live_snapshot.py                 # profile mode (default: ssh)
    python3 scripts/live_snapshot.py --serve         # session: fetch now, refetch on "refresh"
    python3 scripts/live_snapshot.py --local         # run a local aiusage
    python3 scripts/live_snapshot.py --fixture data  # no network: re-emit data/
    python3 scripts/live_snapshot.py --doctor        # validate profile + reachability
    python3 scripts/live_snapshot.py --print-config  # show effective profile (redacted)

Profile file (default ~/.config/kaiusage/kaiusage.env, override KAIUSAGE_CONFIG
or --config) is a conservative KEY=VALUE file. Precedence is:

    CLI flags > environment > profile file > built-in defaults

Important keys: KAIUSAGE_MODE (ssh|local|fixture|offline), KAIUSAGE_SSH_TARGET,
KAIUSAGE_SOURCE_LABEL, KAIUSAGE_REMOTE_BIN, KAIUSAGE_REMOTE_COMMAND,
KAIUSAGE_LOCAL_BIN, KAIUSAGE_FIXTURE_DIR, KAIUSAGE_SSH_KEY, KAIUSAGE_SSH_PORT,
KAIUSAGE_CONNECT_TIMEOUT. See docs/CONNECTING.md.

The merged payload consumed by app/src/data.blood's LivePayload is:

    {"captured_at": "...Z", "source_host": "<label>",
     "periods": {"today": {...}, "week": {...}, "month": {...}, "all": {...}}}

Serve mode frames each payload between @@KAI_BEGIN@@ / @@KAI_END@@ lines so the
TUI can read partial pipe chunks and parse complete frames. Fetch failures are
emitted as {"error": "..."} frames. Only stdout carries protocol data.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BEGIN = "@@KAI_BEGIN@@\n"
END = "@@KAI_END@@"
PERIODS = [("today", "today"), ("week", "7d"), ("month", "30d"), ("all", "all")]
MODES = ("ssh", "local", "fixture", "offline")
KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")

DEFAULTS: dict[str, str] = {
    "KAIUSAGE_MODE": "ssh",
    "KAIUSAGE_SSH_TARGET": "kaiusage-tracker",
    "KAIUSAGE_SOURCE_LABEL": "",
    "KAIUSAGE_REMOTE_BIN": "aiusage",
    "KAIUSAGE_REMOTE_COMMAND": "",
    "KAIUSAGE_LOCAL_BIN": "~/.local/bin/aiusage",
    "KAIUSAGE_FIXTURE_DIR": str(ROOT / "data"),
    "KAIUSAGE_SSH_KEY": "",
    "KAIUSAGE_SSH_PORT": "",
    "KAIUSAGE_CONNECT_TIMEOUT": "6",
}


@dataclass
class Profile:
    mode: str = "ssh"
    ssh_target: str = "kaiusage-tracker"
    source_label: str = ""
    remote_bin: str = "aiusage"
    remote_command: str = ""
    local_bin: str = "~/.local/bin/aiusage"
    fixture_dir: str = ""
    ssh_key: str = ""
    ssh_port: str = ""
    connect_timeout: int = 6
    config_path: str = ""
    config_exists: bool = False
    sources: dict[str, str] = field(default_factory=dict)


def default_config_path() -> Path:
    override = os.environ.get("KAIUSAGE_CONFIG", "").strip()
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "kaiusage" / "kaiusage.env"


def parse_config_file(path: Path) -> dict[str, str]:
    """Parse the conservative KEY=VALUE subset used by kaiusage.env files.

    Values may be bare, single-quoted, or double-quoted. Comments and blank
    lines are ignored. The file is never executed by this parser.
    """
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not KEY_RE.match(key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        else:
            # Bare value: a trailing comment starts at whitespace + '#'.
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        out[key] = value
    return out


def _get(key: str, config: dict[str, str], cli: dict[str, str]) -> tuple[str, str]:
    if cli.get(key):
        return cli[key], "cli"
    if os.environ.get(key):
        return os.environ[key], "env"
    if config.get(key):
        return config[key], "config"
    return DEFAULTS.get(key, ""), "default"


def load_profile(cli_overrides: dict[str, str] | None = None, config_arg: str = "") -> Profile:
    cli_overrides = cli_overrides or {}
    config_path = Path(config_arg).expanduser() if config_arg else default_config_path()
    config = parse_config_file(config_path)
    values: dict[str, str] = {}
    sources: dict[str, str] = {}
    for key in DEFAULTS:
        values[key], sources[key] = _get(key, config, cli_overrides)

    mode = values["KAIUSAGE_MODE"].strip().lower()
    if mode not in MODES:
        raise ValueError(f"KAIUSAGE_MODE must be one of {', '.join(MODES)} (got {mode!r})")

    timeout_raw = values["KAIUSAGE_CONNECT_TIMEOUT"].strip() or "6"
    try:
        timeout = int(timeout_raw)
    except ValueError as exc:
        raise ValueError(f"KAIUSAGE_CONNECT_TIMEOUT must be an integer (got {timeout_raw!r})") from exc
    if not (1 <= timeout <= 120):
        raise ValueError("KAIUSAGE_CONNECT_TIMEOUT must be between 1 and 120")

    port = values["KAIUSAGE_SSH_PORT"].strip()
    if port:
        try:
            port_n = int(port)
        except ValueError as exc:
            raise ValueError(f"KAIUSAGE_SSH_PORT must be an integer (got {port!r})") from exc
        if not (1 <= port_n <= 65535):
            raise ValueError("KAIUSAGE_SSH_PORT must be between 1 and 65535")
        port = str(port_n)

    profile = Profile(
        mode=mode,
        ssh_target=values["KAIUSAGE_SSH_TARGET"].strip(),
        source_label=values["KAIUSAGE_SOURCE_LABEL"].strip(),
        remote_bin=values["KAIUSAGE_REMOTE_BIN"].strip() or "aiusage",
        remote_command=values["KAIUSAGE_REMOTE_COMMAND"].strip(),
        local_bin=values["KAIUSAGE_LOCAL_BIN"].strip() or "~/.local/bin/aiusage",
        fixture_dir=values["KAIUSAGE_FIXTURE_DIR"].strip() or str(ROOT / "data"),
        ssh_key=values["KAIUSAGE_SSH_KEY"].strip(),
        ssh_port=port,
        connect_timeout=timeout,
        config_path=str(config_path),
        config_exists=config_path.exists(),
        sources=sources,
    )
    if profile.mode == "ssh" and not profile.ssh_target:
        raise ValueError("KAIUSAGE_SSH_TARGET is empty; set it to an SSH alias or user@host")
    if profile.remote_command and any(ch.isspace() or ch in ";&|$`\"'\\\n\r" for ch in profile.remote_command):
        raise ValueError("KAIUSAGE_REMOTE_COMMAND must be one command path/name with no arguments")
    return profile


def sanitize_label(raw: str) -> str:
    label = re.sub(r"[^A-Za-z0-9._-]+", "-", raw.strip()).strip("-._")
    return label[:64].strip("-._")


def derive_source_label(profile: Profile) -> str:
    explicit = sanitize_label(profile.source_label)
    if explicit:
        return explicit
    if profile.mode == "local":
        return sanitize_label(socket.gethostname().split(".")[0]) or "local"
    if profile.mode == "fixture":
        return "fixture"
    if profile.mode == "offline":
        return "offline"
    target = profile.ssh_target.strip()
    host = target.split("@", 1)[1] if "@" in target else target
    host = host.strip("[]")
    alias = host.split(".")[0]
    if re.fullmatch(r"[0-9.:]+", alias):  # bare IP: do not print it as the UI label
        return "remote-host"
    return sanitize_label(alias) or "remote-host"


def profile_as_dict(profile: Profile) -> dict:
    return {
        "mode": profile.mode,
        "source_label": derive_source_label(profile),
        "ssh_target": profile.ssh_target,
        "ssh_key": profile.ssh_key,
        "ssh_port": profile.ssh_port,
        "connect_timeout": profile.connect_timeout,
        "remote_bin": profile.remote_bin,
        "remote_command": profile.remote_command,
        "local_bin": profile.local_bin,
        "fixture_dir": profile.fixture_dir,
        "config_path": profile.config_path,
        "config_exists": profile.config_exists,
        "sources": profile.sources,
    }


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run(cmd: list[str], *, timeout: int) -> str:
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip().splitlines()
        tail = " | ".join(detail[-3:]) if detail else "no diagnostic output"
        raise RuntimeError(f"{cmd[0]} failed ({done.returncode}): {tail[:300]}")
    return done.stdout


def _run_period(argv: list[str]) -> dict:
    return json.loads(run(argv, timeout=60))


def fetch_local(profile: Profile) -> dict:
    binary = os.path.expanduser(profile.local_bin)
    if "/" not in binary:
        found = shutil.which(binary)
        if not found:
            raise RuntimeError(f"local aiusage binary not found in PATH: {binary}")
        binary = found
    if not os.access(binary, os.X_OK):
        raise RuntimeError(f"local aiusage binary is not executable: {binary}")

    def one(item: tuple[str, str]) -> tuple[str, dict]:
        key, period = item
        return key, _run_period([binary, "--json", "--period", period])

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        fetched = dict(pool.map(one, PERIODS))
    return {key: fetched[key] for key, _ in PERIODS}


def _remote_bin_expr(remote_bin: str) -> str:
    value = remote_bin.strip() or "aiusage"
    if value == "aiusage":
        return 'command -v aiusage 2>/dev/null || printf %s "$HOME/.local/bin/aiusage"'
    if value.startswith("~/"):
        return '"$HOME"/' + shlex.quote(value[2:])
    if value.startswith("~"):
        return '"$HOME"/' + shlex.quote(value[1:].lstrip("/"))
    return shlex.quote(value)


def build_remote_command(profile: Profile) -> str:
    """Shell program run on the tracker host; emits the @@KAIUSAGE marker protocol."""
    if profile.remote_command:
        return shlex.quote(profile.remote_command)
    bin_expr = _remote_bin_expr(profile.remote_bin)
    lines = [
        "set -eu",
        f"BIN=$({bin_expr})",
        'd=$(mktemp -d); trap \'rm -rf "$d"\' EXIT; fail=0',
    ]
    for key, period in PERIODS:
        lines.append(f'("$BIN" --json --period {period} > "$d/{key}") & p_{key}=$!')
    for key, _ in PERIODS:
        lines.append(f'wait $p_{key} || fail=1')
    lines.append('[ "$fail" -eq 0 ] || exit 1')
    for key, _ in PERIODS:
        lines.append(f'printf "\\n@@KAIUSAGE:{key}@@\\n"; cat "$d/{key}"')
    return "; ".join(lines)


def ssh_argv(profile: Profile) -> list[str]:
    cmd = [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", f"ConnectTimeout={profile.connect_timeout}",
        "-o", "ServerAliveInterval=5",
        "-o", "ServerAliveCountMax=2",
    ]
    if profile.ssh_key:
        cmd += ["-i", os.path.expanduser(profile.ssh_key), "-o", "IdentitiesOnly=yes"]
    if profile.ssh_port:
        cmd += ["-p", profile.ssh_port]
    cmd += [profile.ssh_target, build_remote_command(profile)]
    return cmd


def fetch_ssh(profile: Profile) -> dict:
    raw = run(ssh_argv(profile), timeout=max(30, profile.connect_timeout + 45))
    docs: dict[str, dict] = {}
    for part in raw.split("@@KAIUSAGE:"):
        if not part.strip():
            continue
        name, _, body = part.partition("@@")
        try:
            docs[name] = json.loads(body.strip())
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"tracker returned invalid JSON for {name}: {exc}") from exc
    missing = [key for key, _ in PERIODS if key not in docs]
    if missing:
        raise RuntimeError(f"tracker response did not include: {', '.join(missing)}")
    return {key: docs[key] for key, _ in PERIODS}


def fetch_fixture_dict(path: Path) -> dict:
    return {key: json.loads((path / f"{key}.json").read_text()) for key, _ in PERIODS}


def fetch(profile: Profile) -> dict:
    if profile.mode == "local":
        return fetch_local(profile)
    if profile.mode == "fixture":
        return fetch_fixture_dict(Path(profile.fixture_dir).expanduser())
    if profile.mode == "offline":
        raise RuntimeError("offline mode: no live fetch configured")
    return fetch_ssh(profile)


def build_payload(profile: Profile) -> dict:
    return {
        "captured_at": utc_now(),
        "source_host": derive_source_label(profile),
        "periods": fetch(profile),
    }


def emit_frame(obj: dict) -> None:
    sys.stdout.write(BEGIN + json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n" + END + "\n")
    sys.stdout.flush()


def serve(profile: Profile) -> int:
    while True:
        try:
            emit_frame(build_payload(profile))
        except Exception as exc:  # noqa: BLE001 - shown in the TUI status line
            emit_frame({"error": " ".join(str(exc).split())[:360]})
        try:
            line = sys.stdin.readline()
        except KeyboardInterrupt:
            return 0
        if not line:
            return 0
        while not line.strip():
            line = sys.stdin.readline()
            if not line:
                return 0


def _check(name: str, ok: bool, detail: str) -> dict:
    return {"name": name, "status": "ok" if ok else "fail", "detail": detail}


def run_doctor(profile: Profile) -> tuple[bool, dict]:
    checks: list[dict] = []
    checks.append(_check(
        "profile",
        True,
        f"mode={profile.mode} source={derive_source_label(profile)} config={profile.config_path} "
        f"({'found' if profile.config_exists else 'defaults (no file)'})",
    ))
    payload = None
    fetch_error = ""
    try:
        if profile.mode == "ssh":
            ssh = shutil.which("ssh")
            checks.append(_check("ssh client", bool(ssh), ssh or "ssh not found in PATH"))
            if ssh:
                payload = build_payload(profile)
        elif profile.mode == "local":
            binary = os.path.expanduser(profile.local_bin)
            found = shutil.which(binary) if "/" not in binary else (binary if os.access(binary, os.X_OK) else None)
            checks.append(_check("local aiusage", bool(found), str(found or binary)))
            if found:
                payload = build_payload(profile)
        elif profile.mode == "fixture":
            fixture = Path(profile.fixture_dir).expanduser()
            files_ok = all((fixture / f"{key}.json").exists() for key, _ in PERIODS)
            checks.append(_check("fixture files", files_ok, str(fixture)))
            if files_ok:
                payload = build_payload(profile)
        else:  # offline
            checks.append(_check("offline", True, "bundled snapshot only; no remote fetch"))
    except Exception as exc:  # noqa: BLE001 - doctor reports, never stacks
        fetch_error = " ".join(str(exc).split())[:300]
    if payload is not None:
        month = payload["periods"]["month"]["usage"]
        checks.append(_check(
            "fetch",
            True,
            f"{payload['source_host']} month calls={month.get('calls', 0):,} at {payload['captured_at']}",
        ))
    elif profile.mode != "offline":
        checks.append(_check("fetch", False, fetch_error or "fetch did not run"))
    report = {"profile": profile_as_dict(profile), "checks": checks, "ok": all(c["status"] == "ok" for c in checks)}
    return report["ok"], report


def cli_overrides(args: argparse.Namespace) -> dict[str, str]:
    out: dict[str, str] = {}
    if args.mode:
        out["KAIUSAGE_MODE"] = args.mode
    if args.local:
        out["KAIUSAGE_MODE"] = "local"
    if args.fixture:
        out["KAIUSAGE_MODE"] = "fixture"
        out["KAIUSAGE_FIXTURE_DIR"] = str(args.fixture)
    if args.ssh_target:
        out["KAIUSAGE_SSH_TARGET"] = args.ssh_target
    if args.source_label:
        out["KAIUSAGE_SOURCE_LABEL"] = args.source_label
    if args.remote_bin:
        out["KAIUSAGE_REMOTE_BIN"] = args.remote_bin
    if args.remote_command:
        out["KAIUSAGE_REMOTE_COMMAND"] = args.remote_command
    if args.local_bin:
        out["KAIUSAGE_LOCAL_BIN"] = args.local_bin
    if args.ssh_key:
        out["KAIUSAGE_SSH_KEY"] = args.ssh_key
    if args.ssh_port:
        out["KAIUSAGE_SSH_PORT"] = str(args.ssh_port)
    if args.fixture_dir:
        out["KAIUSAGE_FIXTURE_DIR"] = args.fixture_dir
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--serve", action="store_true", help="stay alive and refetch on stdin lines")
    ap.add_argument("--local", action="store_true", help="run aiusage on this machine")
    ap.add_argument("--fixture", type=Path, default=None, help="use an existing four-file fixture directory")
    ap.add_argument("--mode", choices=MODES, default=None, help="connection mode (overrides profile file)")
    ap.add_argument("--config", default="", help="profile file path (default: $KAIUSAGE_CONFIG or ~/.config/kaiusage/kaiusage.env)")
    ap.add_argument("--ssh-target", default="", help="SSH alias or user@host for ssh mode")
    ap.add_argument("--source-label", default="", help="display label for the tracker host")
    ap.add_argument("--remote-bin", default="", help="aiusage command/path on the tracker host")
    ap.add_argument("--remote-command", default="", help="single forced-command wrapper on the tracker host")
    ap.add_argument("--local-bin", default="", help="local aiusage command/path for local mode")
    ap.add_argument("--fixture-dir", default="", help="fixture directory for fixture mode")
    ap.add_argument("--ssh-key", default="", help="identity file for ssh mode")
    ap.add_argument("--ssh-port", type=int, default=0, help="SSH port for ssh mode")
    ap.add_argument("--doctor", action="store_true", help="validate the profile and try one fetch")
    ap.add_argument("--doctor-json", action="store_true", help="doctor report as JSON")
    ap.add_argument("--print-config", action="store_true", help="print the effective profile as JSON and exit")
    args = ap.parse_args(argv)

    try:
        profile = load_profile(cli_overrides(args), args.config)
    except (ValueError, OSError) as exc:
        print(f"kaiusage profile: {' '.join(str(exc).split())}", file=sys.stderr)
        return 2

    if args.print_config:
        sys.stdout.write(json.dumps(profile_as_dict(profile), indent=2) + "\n")
        return 0
    if args.doctor or args.doctor_json:
        ok, report = run_doctor(profile)
        if args.doctor_json:
            sys.stdout.write(json.dumps(report, separators=(",", ":")) + "\n")
        else:
            for item in report["checks"]:
                mark = "PASS" if item["status"] == "ok" else "FAIL"
                print(f"{mark}  {item['name']}: {item['detail']}")
            print("doctor: ok" if ok else "doctor: FAILED — see docs/CONNECTING.md")
        return 0 if ok else 1
    if args.serve:
        return serve(profile)
    try:
        sys.stdout.write(json.dumps(build_payload(profile), ensure_ascii=False, separators=(",", ":")))
    except Exception as exc:  # noqa: BLE001
        print(f"kaiusage refresh: {' '.join(str(exc).split())}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
