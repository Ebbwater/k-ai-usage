#!/usr/bin/env python3
"""Machine-agnostic local tracker: emit the `aiusage --json --period P` contract
from whatever local sources exist on this machine.

Discovery (all optional, all read-only, no gateway required):
  1. Usage adapters, merged (not either/or): a reachable local magpie
     gateway at MAGPIE_GATEWAY (default http://127.0.0.1:3425) is authoritative
     for the provider/model routes it reports; local agent state fills every
     route the gateway does not cover:
       - OpenCode `opencode.db` assistant messages (per-call tokens/timing;
         the stored cost is almost always 0, so pricing falls through below)
       - Hermes `state.db` session-model aggregates (estimated cost when recorded)
       - Claude Code `~/.claude/projects/**/*.jsonl` assistant usage blocks
       - Codex session rollouts (`~/.codex/sessions/**/rollout-*.jsonl`)
  2. Pricing (dep-free): cost resolution per event is source cost > known-free
     (`*-free` models, Ollama, KAIUSAGE_FREE_PROVIDERS) > vendored token price
     table (`scripts/prices.json`, fitted by `scripts/fit_prices.py` from
     gateway snapshots; override with KAIUSAGE_PRICES_JSON) > honest
     `unpriced` (counted, excluded from spend, never silently $0).
  3. Local subscription quotas: Anthropic (Claude credentials), Codex
     (ChatGPT backend), and agy (`agy usage --json`, Gemini Models limits),
     added when not already provided by a local gateway.

Accounts and quota users are labelled with the local host (`<host>/<provider>/<non-secret identity>`)
so machines with different provider logins never collide.

Overrides: OPENCODE_DB, HERMES_HOME, HERMES_STATE_DB, HERMES_AUTH_PATH,
HERMES_STATE_DB, CLAUDE_JSON, CLAUDE_CREDENTIALS, CODEX_HOME, CODEX_AUTH,
AIUSAGE_LOCAL_HOST, MAGPIE_GATEWAY, KAIUSAGE_LOCAL_GATEWAY_TIMEOUT,
ANTHROPIC_* / CODEX_* quota and cache overrides.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import fcntl
import ipaddress
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path


def _host_label(raw: str) -> str:
    label = re.sub(r"[^A-Za-z0-9._-]+", "-", (raw or "").strip()).strip("-._")
    return label[:48] or "local"


def _pick_file(env_name: str, candidates: list[str]) -> str:
    explicit = os.environ.get(env_name, "").strip()
    if explicit:
        return os.path.expanduser(explicit)
    for candidate in candidates:
        path = os.path.expanduser(candidate)
        if os.path.exists(path):
            return path
    for candidate in candidates:
        if candidate:
            return os.path.expanduser(candidate)
    return ""


def _pick_existing(env_name: str, candidates: list[str]) -> str:
    """Like _pick_file, but returns the first existing path (or '')."""
    explicit = os.environ.get(env_name, "").strip()
    if explicit:
        return os.path.expanduser(explicit)
    for candidate in candidates:
        path = os.path.expanduser(candidate)
        if os.path.exists(path):
            return path
    return ""


HOST = _host_label(os.environ.get("AIUSAGE_LOCAL_HOST", "").strip() or socket.gethostname().split(".")[0] or "local")
XDG_DATA = os.environ.get("XDG_DATA_HOME", "").strip() or "~/.local/share"
XDG_CONFIG = os.environ.get("XDG_CONFIG_HOME", "").strip() or "~/.config"
XDG_CACHE = os.environ.get("XDG_CACHE_HOME", "").strip() or "~/.cache"
HERMES_HOME = os.environ.get("HERMES_HOME", "").strip() or "~/.hermes"
CODEX_HOME = os.environ.get("CODEX_HOME", "").strip() or "~/.codex"
OPENCODE_DB = _pick_file("OPENCODE_DB", [
    os.path.join(XDG_DATA, "opencode", "opencode.db"),
    "~/.local/share/opencode/opencode.db",
    os.path.join(HERMES_HOME, "opencode.db"),
])
HERMES_STATE_DB = _pick_file("HERMES_STATE_DB", [
    os.path.join(HERMES_HOME, "state.db"),
    "~/.hermes/state.db",
])
HERMES_AUTH = _pick_file("HERMES_AUTH_PATH", [
    os.path.join(HERMES_HOME, "auth.json"),
    "~/.hermes/auth.json",
])
CLAUDE_JSON = _pick_file("CLAUDE_JSON", [
    "~/.claude.json",
    os.path.join(XDG_CONFIG, "claude", "claude.json"),
])
CLAUDE_CREDENTIALS = _pick_file("CLAUDE_CREDENTIALS", [
    "~/.claude/.credentials.json",
    os.path.join(XDG_CONFIG, "claude", ".credentials.json"),
])
CODEX_AUTH = _pick_existing("CODEX_AUTH", [
    os.path.join(CODEX_HOME, "auth.json"),
    "~/.codex/auth.json",
])
CLAUDE_PROJECTS_DIR = _pick_file("KAIUSAGE_CLAUDE_PROJECTS_DIR", [
    os.environ.get("CLAUDE_PROJECTS_DIR", "").strip(),
    "~/.claude/projects",
])
CODEX_SESSIONS_DIR = _pick_file("KAIUSAGE_CODEX_SESSIONS_DIR", [
    os.environ.get("CODEX_SESSIONS_DIR", "").strip(),
    os.path.join(CODEX_HOME, "sessions"),
])
PRICES_FILE = os.environ.get("KAIUSAGE_PRICES_JSON", "").strip()
FREE_PROVIDERS = {
    *(p.strip().lower() for p in os.environ.get("KAIUSAGE_FREE_PROVIDERS", "").split(",") if p.strip()),
    "ollama",
}
ANTHROPIC_TOKEN_URL = os.environ.get("ANTHROPIC_TOKEN_URL", "https://platform.claude.com/v1/oauth/token")
ANTHROPIC_USAGE_URL = os.environ.get("ANTHROPIC_USAGE_URL", "https://api.anthropic.com/api/oauth/usage")
ANTHROPIC_CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
ANTHROPIC_CACHE_AFTER = 300.0
ANTHROPIC_CACHE_FILE = os.path.expanduser(
    os.environ.get(
        "ANTHROPIC_CACHE_FILE",
        os.path.join(XDG_CACHE, "aiusage", f"anthropic-oauth-{HOST}.json"),
    )
)
CODEX_USAGE_URL = os.environ.get("CODEX_USAGE_URL", "https://chatgpt.com/backend-api/wham/usage")
CODEX_CACHE_FILE = os.path.expanduser(
    os.environ.get(
        "CODEX_CACHE_FILE",
        os.path.join(XDG_CACHE, "aiusage", f"codex-oauth-{HOST}.json"),
    )
)
MAGPIE_GATEWAY = os.environ.get("MAGPIE_GATEWAY", "http://127.0.0.1:3425").rstrip("/")
LOCAL_GATEWAY_TIMEOUT = float(os.environ.get("KAIUSAGE_LOCAL_GATEWAY_TIMEOUT", "1.5"))
AGY_BIN = os.environ.get("AGY_BIN", "").strip() or shutil.which("agy") or ""
AGY_SCOPE_FILE = _pick_existing("AGY_SCOPE_FILE", [
    os.path.join(XDG_CONFIG, "antigravity", "credential-user-scope"),
    "~/.config/antigravity/credential-user-scope",
])
AGY_CACHE_FILE = os.path.expanduser(
    os.environ.get(
        "AGY_CACHE_FILE",
        os.path.join(XDG_CACHE, "aiusage", f"agy-usage-{HOST}.json"),
    )
)
AGY_USAGE_TIMEOUT = float(os.environ.get("AGY_USAGE_TIMEOUT", "10"))

FIELDS = (
    "calls", "errors", "retried", "input", "output", "cache_read", "cache_write",
    "reasoning", "cost", "unpriced", "timed", "ttft_ms", "decode_ms", "decode_out", "decode_n",
)
INT_FIELDS = {
    "calls", "errors", "retried", "input", "output", "cache_read", "cache_write",
    "reasoning", "unpriced", "timed", "ttft_ms", "decode_ms", "decode_out", "decode_n",
}


def _empty_totals() -> dict:
    return {k: (0.0 if k == "cost" else 0) for k in FIELDS}


def _add(into: dict, row: dict) -> None:
    for key in FIELDS:
        if key == "cost":
            into[key] += float(row.get(key) or 0.0)
        else:
            into[key] += int(row.get(key) or 0)


def _jwt_claims(token: str) -> dict:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        obj = json.loads(base64.urlsafe_b64decode(payload))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _read_json(path: str):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except Exception:
        return None


_PROVIDER_ALIASES = {
    "openai-codex": "codex", "openai_codex": "codex", "codex": "codex", "codex-cli": "codex",
    "anthropic": "anthropic", "anthropic-oauth": "anthropic", "claude": "anthropic", "claude-code": "anthropic",
    "commandcode": "commandcode", "command-code": "commandcode", "commandcode-anthropic": "commandcode",
    "opencode-go": "opencode-go", "opencode_go": "opencode-go",
    "opencode-zen-free": "opencode-zen-free", "opencode_zen_free": "opencode-zen-free",
    "opencode": "opencode", "opencode-zen": "opencode",
    "nous": "nous-portal", "nous-portal": "nous-portal", "nous_portal": "nous-portal",
    "ollama-cloud": "ollama-cloud", "ollama": "ollama-cloud",
    "zcode": "zcode", "qoder": "qoder", "anyrouter": "anyrouter",
    "openrouter": "openrouter", "openai": "openai",
}


def canonical_provider(raw: str) -> str:
    rp = (raw or "").strip()
    key = rp.lower()
    if not key:
        return "custom"
    return _PROVIDER_ALIASES.get(key, rp)


def _entries_for(auth: dict, provider_key: str) -> list[dict]:
    out: list[dict] = []
    pools = auth.get("credential_pool") if isinstance(auth.get("credential_pool"), dict) else {}
    for entry in pools.get(provider_key) or []:
        if isinstance(entry, dict):
            out.append(entry)
    provs = auth.get("providers") if isinstance(auth.get("providers"), dict) else {}
    first = provs.get(provider_key)
    if isinstance(first, dict):
        out.append(first)
    return out


def _entry_ref(entry: dict, host: str, canon: str) -> str:
    """Stable, non-secret identity fragment from a credential entry."""
    token = str(entry.get("access_token") or entry.get("token") or "")
    claims = _jwt_claims(token) if token else {}
    auth_claim = claims.get("https://api.openai.com/auth")
    if canon == "codex" and isinstance(auth_claim, dict):
        acct = str(auth_claim.get("chatgpt_account_id") or "")
        if acct:
            return acct[:8]
    for key in ("email", "account_id", "account", "chatgpt_account_id"):
        val = entry.get(key)
        if isinstance(val, str) and val.strip():
            return re.sub(r"[\s/]+", "_", val.strip())[:64]
    for key in ("email", "emailAddress", "sub"):
        val = claims.get(key)
        if isinstance(val, str) and val.strip():
            return re.sub(r"[\s/]+", "_", val.strip())[:64]
    if isinstance(auth_claim, dict):
        acct = str(auth_claim.get("chatgpt_account_id") or "")
        if acct:
            return acct[:8]
    label = str(entry.get("label") or entry.get("id") or entry.get("source") or "login")
    return re.sub(r"[\s/]+", "_", label.strip())[:64] or "login"


def load_identities() -> dict:
    """Local login identities; labels are always host-prefixed and non-secret."""
    auth = _read_json(HERMES_AUTH)
    if not isinstance(auth, dict):
        auth = {}

    refs: dict[str, str] = {}
    auth_keys: set[str] = set()
    if isinstance(auth.get("credential_pool"), dict):
        auth_keys.update(str(k) for k in auth["credential_pool"].keys())
    if isinstance(auth.get("providers"), dict):
        auth_keys.update(str(k) for k in auth["providers"].keys())
    for key in sorted(auth_keys):
        canon = canonical_provider(key)
        entries = _entries_for(auth, key)
        if entries:
            refs[canon] = f"{HOST}/{canon}/{_entry_ref(entries[0], HOST, canon)}"

    # Codex: Hermes credential pool first, then native Codex auth.json singleton.
    codex = refs.get("codex", f"{HOST}/codex")
    codex_plan = ""
    for entry in _entries_for(auth, "openai-codex"):
        token = str(entry.get("access_token") or "")
        claims = _jwt_claims(token) if token else {}
        acct = claims.get("https://api.openai.com/auth") if isinstance(claims.get("https://api.openai.com/auth"), dict) else {}
        codex_plan = str(acct.get("chatgpt_plan_type") or "")
        break
    if codex == f"{HOST}/codex" and CODEX_AUTH:
        ca = _read_json(CODEX_AUTH)
        if isinstance(ca, dict):
            tok_obj = ca.get("tokens") if isinstance(ca.get("tokens"), dict) else {}
            tok = str(tok_obj.get("access_token") or tok_obj.get("accessToken") or "")
            acct_id = str(tok_obj.get("account_id") or "")
            if not acct_id and tok:
                claims = _jwt_claims(tok)
                acct = claims.get("https://api.openai.com/auth") if isinstance(claims.get("https://api.openai.com/auth"), dict) else {}
                acct_id = str(acct.get("chatgpt_account_id") or "")
                codex_plan = str(acct.get("chatgpt_plan_type") or codex_plan)
            if acct_id:
                codex = f"{HOST}/codex/{acct_id[:8]}"
                refs["codex"] = codex

    # Anthropic: Claude CLI account email (preferred), else Hermes credential label.
    claude_email = ""
    cj = _read_json(CLAUDE_JSON)
    if isinstance(cj, dict):
        oa = cj.get("oauthAccount") if isinstance(cj.get("oauthAccount"), dict) else {}
        claude_email = str(oa.get("emailAddress") or "")
    if claude_email:
        anthropic = f"{HOST}/anthropic/{re.sub(r'[^A-Za-z0-9@._+-]+', '_', claude_email)}"
    else:
        anthropic = refs.get("anthropic", f"{HOST}/anthropic/claude")
    refs["anthropic"] = anthropic
    refs["codex"] = codex

    return {
        "host": HOST,
        "codex": codex,
        "codex_plan": codex_plan,
        "anthropic": anthropic,
        "claude_email": claude_email,
        "refs": refs,
    }


def map_provider(raw: str, source: str, ids: dict) -> tuple[str, str]:
    rp = (raw or "").strip()
    canon = canonical_provider(rp)
    refs = ids.get("refs") or {}
    if canon == "codex":
        return "codex", ids["codex"]
    if canon == "anthropic":
        return "anthropic", ids["anthropic"]
    if canon in refs:
        return canon, refs[canon]
    if source == "hermes":
        if canon == "custom":
            return "custom", f"{ids['host']}/hermes/custom"
        return canon, f"{ids['host']}/hermes/{canon}"
    if canon == "custom":
        return "custom", f"{ids['host']}/opencode/custom"
    return canon, f"{ids['host']}/opencode/{canon}"


def _local_tz(now: float) -> dt.tzinfo:
    return dt.datetime.fromtimestamp(now).astimezone().tzinfo or dt.timezone.utc


def _iso(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch).astimezone().isoformat()


def _day_label(day: dt.date) -> str:
    return f"{day.strftime('%b')} {day.day}"


def period_bounds(period: str, now: float, earliest: float | None = None) -> dict:
    tz = _local_tz(now)
    now_local = dt.datetime.fromtimestamp(now).astimezone()
    if period == "today":
        start = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
        buckets = []
        for i in range(24):
            b = start + dt.timedelta(hours=i)
            buckets.append((b.isoformat(), f"{i:02d}", int(b.timestamp())))
        return {"start": start.timestamp(), "bucket": "hour", "since": start.isoformat(), "buckets": buckets, "tz": tz}
    if period in ("7d", "30d"):
        n = 7 if period == "7d" else 30
        end_day = now_local.date()
        first_day = end_day - dt.timedelta(days=n - 1)
        buckets = []
        for i in range(n):
            day = first_day + dt.timedelta(days=i)
            bdt = dt.datetime.combine(day, dt.time.min, tzinfo=tz)
            buckets.append((bdt.isoformat(), _day_label(day), int(bdt.timestamp())))
        first_dt = dt.datetime.combine(first_day, dt.time.min, tzinfo=tz)
        return {"start": first_dt.timestamp(), "bucket": "day", "since": first_dt.isoformat(), "buckets": buckets, "tz": tz}
    # all: weekly buckets from the Monday of the earliest event week through this week.
    now_day = now_local.date()
    current_monday = now_day - dt.timedelta(days=now_day.weekday())
    if earliest is None:
        earliest_day = current_monday
    else:
        ed = dt.datetime.fromtimestamp(earliest).astimezone().date()
        earliest_day = ed - dt.timedelta(days=ed.weekday())
        if earliest_day > current_monday:
            earliest_day = current_monday
    buckets = []
    cursor = earliest_day
    while cursor <= current_monday:
        bdt = dt.datetime.combine(cursor, dt.time.min, tzinfo=tz)
        buckets.append((bdt.isoformat(), _day_label(cursor), int(bdt.timestamp())))
        cursor += dt.timedelta(days=7)
    first_dt = dt.datetime.combine(earliest_day, dt.time.min, tzinfo=tz)
    return {"start": first_dt.timestamp() if earliest is not None else None, "bucket": "week", "since": first_dt.isoformat(), "buckets": buckets, "tz": tz}


def _bucket_index(ts: float, period: str, info: dict, now: float) -> int | None:
    local = dt.datetime.fromtimestamp(ts).astimezone()
    buckets = info["buckets"]
    if period == "today":
        start = info["start"]
        if ts < start:
            return None
        delta = local - dt.datetime.fromtimestamp(start).astimezone()
        idx = int((local.date() - dt.datetime.fromtimestamp(start).astimezone().date()).days * 24 + local.hour)
        if idx < 0 or idx >= 24:
            return None
        return idx
    if period in ("7d", "30d"):
        if ts < info["start"]:
            return None
        first_day = dt.datetime.fromtimestamp(info["start"]).astimezone().date()
        idx = (local.date() - first_day).days
        if idx < 0 or idx >= len(buckets):
            return None
        return idx
    # weekly all
    if ts < info["start"]:
        return None
    first_monday = dt.datetime.fromtimestamp(info["start"]).astimezone().date()
    day = local.date() - dt.timedelta(days=local.weekday())
    idx = (day - first_monday).days // 7
    if idx < 0 or idx >= len(buckets):
        return None
    return idx


def _base_event() -> dict:
    return _empty_totals() | {"agent": "", "provider": "", "account": "", "model": "", "session": ""}


# ------------------------------------------------------------- dep-free pricing --
# Rates are USD per 1M tokens: input / output / cache_read / cache_write.
# Reasoning tokens are billed at the output rate (the convention the gateway
# snapshots fit). The embedded defaults cover the DeepSeek family even when
# prices.json is absent; scripts/prices.json (fit_prices.py) overrides/extends.
_DEFAULT_PRICES = {
    "deepseek-v4.1-flash": {"input": 0.125927, "output": 0.381234, "cache_read": 0.003533, "cache_write": 0.125927},
    "deepseek-v4-flash": {"input": 0.125927, "output": 0.381234, "cache_read": 0.003533, "cache_write": 0.125927},
    "deepseek-v4-pro": {"input": 0.666868, "output": 0.794746, "cache_read": 0.026604, "cache_write": 0.666868},
}
_PRICES_CACHE: dict = {}


def _prices_path() -> str:
    if PRICES_FILE:
        return os.path.expanduser(PRICES_FILE)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "prices.json")


def _load_price_models() -> dict:
    path = _prices_path()
    try:
        sig = (path, os.path.getmtime(path))
    except OSError:
        sig = (path, None)
    if _PRICES_CACHE.get("sig") == sig and "models" in _PRICES_CACHE:
        return _PRICES_CACHE["models"]
    models = {k: dict(v) for k, v in _DEFAULT_PRICES.items()}
    try:
        with open(path, encoding="utf-8") as fh:
            payload = json.load(fh)
        entries = payload.get("models") if isinstance(payload, dict) else None
        if isinstance(entries, dict):
            for key, rates in entries.items():
                if isinstance(rates, dict) and any(
                    isinstance(rates.get(f), (int, float)) for f in ("input", "output")
                ):
                    models[str(key).strip().lower()] = rates
    except Exception:
        pass
    _PRICES_CACHE["sig"] = sig
    _PRICES_CACHE["models"] = models
    return models


def _model_variants(model: str) -> list[str]:
    """Lookup keys for a model id, richest first.

    `commandcode/deepseek/deepseek-v4.1-flash-fast` yields the full id,
    `commandcode/deepseek-v4.1-flash`, `deepseek/deepseek-v4.1-flash`,
    `deepseek-v4.1-flash`, plus context/variant-stripped forms
    (`-900k` context suffix, `-fast` speed suffix).
    """
    parts = [p for p in (model or "").strip().lower().split("/") if p]
    if not parts:
        return []
    out: list[str] = []

    def add(x: str) -> None:
        cleaned = re.sub(r"-\d+k$", "", re.sub(r"-fast$", "", x))
        for cand in (x, cleaned):
            if cand and cand not in out:
                out.append(cand)

    add("/".join(parts))
    if len(parts) >= 2:
        add(f"{parts[0]}/{parts[-1]}")
        add("/".join(parts[-2:]))
    add(parts[-1])
    return out


def _price_lookup(provider: str, model: str) -> dict | None:
    models = _load_price_models()
    prov = (provider or "").strip().lower()
    for variant in _model_variants(model):
        for key in (f"{prov}/{variant}" if prov else "", variant):
            if key and key in models:
                return models[key]
    return None


def _is_free(provider: str, model: str) -> bool:
    if (provider or "").strip().lower() in FREE_PROVIDERS:
        return True
    last = (model or "").strip().lower().rstrip("/").split("/")[-1]
    return last.endswith("-free") or last.endswith(":free") or last == "free"


def _strip_jsonc(text: str) -> str:
    """Remove // and /* */ comments and trailing commas, respecting strings."""
    out: list[str] = []
    i, n = 0, len(text)
    in_str = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
        elif ch == ",":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "}]":
                i += 1  # trailing comma: drop it
            else:
                out.append(ch)
                i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


_LOCAL_PROVIDERS_CACHE: dict = {}


def _local_provider_names() -> set[str]:
    """OpenCode providers configured with a private/loopback/CGNAT baseURL.

    Self-hosted providers (local model servers on LAN/Tailscale addresses)
    have no per-token bill; classifying them free keeps the unpriced count
    meaningful. The magpie provider is excluded: it is a gateway to paid
    upstreams, so its unpriced routes stay unpriced (its priced routes are
    matched by the price table before this check anyway).
    """
    if "names" in _LOCAL_PROVIDERS_CACHE:
        return _LOCAL_PROVIDERS_CACHE["names"]
    names: set[str] = set()
    cfg_dir = os.path.expanduser(os.path.join(XDG_CONFIG, "opencode"))
    for fname in ("opencode.jsonc", "opencode.json"):
        path = os.path.join(cfg_dir, fname)
        try:
            with open(path, encoding="utf-8") as fh:
                cfg = json.loads(_strip_jsonc(fh.read()))
        except Exception:
            continue
        providers = cfg.get("provider") if isinstance(cfg, dict) else None
        if not isinstance(providers, dict):
            continue
        for name, spec in providers.items():
            if str(name).strip().lower() == "magpie" or not isinstance(spec, dict):
                continue
            options = spec.get("options") if isinstance(spec.get("options"), dict) else {}
            host = urllib.parse.urlparse(str(options.get("baseURL") or "")).hostname or ""
            is_local = host in ("localhost",) or host.endswith((".local", ".lan", ".internal"))
            if not is_local and host:
                try:
                    is_local = not ipaddress.ip_address(host).is_global
                except ValueError:
                    is_local = False
            if is_local:
                names.add(str(name).strip().lower())
    _LOCAL_PROVIDERS_CACHE["names"] = names
    return names


def _apply_price(ev: dict) -> None:
    """Resolve ev cost in place: source > free > price table > unpriced.

    Sets ev["cost"], ev["unpriced"] (in calls) and ev["_cost_source"] for the
    snapshot note. A source-recorded $0 is *not* trusted as priced: agent
    state files store cost=0 for subscription/internal routes, which is how
    priced providers used to render as silently $0 in the overview.
    """
    calls = int(ev.get("calls") or 0) or 1
    source_cost = float(ev.get("cost") or 0.0)
    if source_cost > 0:
        ev["cost"] = source_cost
        ev["unpriced"] = 0
        ev["_cost_source"] = "source"
        return
    ev["cost"] = 0.0
    if _is_free(str(ev.get("provider") or ""), str(ev.get("model") or "")):
        ev["unpriced"] = 0
        ev["_cost_source"] = "free"
        return
    rates = _price_lookup(str(ev.get("provider") or ""), str(ev.get("model") or ""))
    if rates is not None:
        def rate(field: str, fallback: float) -> float:
            val = rates.get(field)
            return float(val) if isinstance(val, (int, float)) else fallback

        r_in = rate("input", 0.0)
        ev["cost"] = (
            int(ev.get("input") or 0) * r_in
            + (int(ev.get("output") or 0) + int(ev.get("reasoning") or 0)) * rate("output", r_in)
            + int(ev.get("cache_read") or 0) * rate("cache_read", 0.0)
            + int(ev.get("cache_write") or 0) * rate("cache_write", r_in)
        ) / 1e6
        ev["unpriced"] = 0
        ev["_cost_source"] = "price-table"
        return
    if str(ev.get("provider") or "").strip().lower() in _local_provider_names():
        ev["unpriced"] = 0
        ev["_cost_source"] = "free"
        return
    ev["unpriced"] = calls
    ev["_cost_source"] = "unpriced"


def _coverage_key(provider: str, model: str) -> tuple[str, str]:
    """(provider, basename-model) key matching local events to gateway routes.

    Magpie-routed local events carry provider `magpie` with the real route in
    the model id (`commandcode/deepseek/…`); unwrap that prefix so coverage
    compares equal to the gateway's own (commandcode, deepseek/…) rows.
    """
    prov = (provider or "").strip().lower()
    parts = [p for p in (model or "").strip().lower().split("/") if p]
    if prov == "magpie" and len(parts) >= 3:
        prov, parts = parts[0], parts[1:]
    base = parts[-1] if parts else ""
    base = re.sub(r"-\d+k$", "", re.sub(r"-fast$", "", base))
    return prov, base


def _iso_to_epoch(value) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            dtv = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            if dtv.tzinfo is None:
                dtv = dtv.replace(tzinfo=dt.timezone.utc)
            return dtv.timestamp()
        except ValueError:
            return 0.0
    return 0.0


def _sqlite_uri(path: str) -> str:
    return f"file:{urllib.parse.quote(os.path.abspath(path))}?mode=ro"


def _opencode_events(cutoff: float | None, ids: dict) -> list[dict]:
    """OpenCode assistant messages: one event per API response, with per-call tokens."""
    events: list[dict] = []
    if OPENCODE_DB and os.path.exists(OPENCODE_DB):
        try:
            conn = sqlite3.connect(_sqlite_uri(OPENCODE_DB), uri=True)
            if cutoff is None:
                rows = conn.execute("select session_id, time_created, data from session_message where type='assistant'").fetchall()
            else:
                rows = conn.execute(
                    "select session_id, time_created, data from session_message where type='assistant' and time_created >= ?",
                    (int(cutoff * 1000),),
                ).fetchall()
            conn.close()
            for session_id, created_ms, raw in rows:
                try:
                    obj = json.loads(raw)
                except Exception:
                    continue
                ts = float(obj.get("time", {}).get("created") or created_ms or 0) / 1000.0
                if ts <= 0:
                    continue
                model_obj = obj.get("model") if isinstance(obj.get("model"), dict) else {}
                raw_provider = str(model_obj.get("providerID") or "")
                provider, account = map_provider(raw_provider, "opencode", ids)
                model = str(model_obj.get("id") or "unknown")
                tokens = obj.get("tokens") if isinstance(obj.get("tokens"), dict) else {}
                cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
                ev = _base_event()
                ev.update({
                    "ts": ts,
                    "agent": "opencode",
                    "provider": provider,
                    "account": account,
                    "model": model,
                    "session": str(session_id or ""),
                    "calls": 1,
                    "input": int(tokens.get("input") or 0),
                    "output": int(tokens.get("output") or 0),
                    "reasoning": int(tokens.get("reasoning") or 0),
                    "cache_read": int(cache.get("read") or 0),
                    "cache_write": int(cache.get("write") or 0),
                    "cost": float(obj.get("cost") or 0.0),
                })
                finish = str(obj.get("finish") or "").lower()
                if finish in {"error", "aborted", "failed"} or obj.get("error"):
                    ev["errors"] = 1
                timing = obj.get("time") if isinstance(obj.get("time"), dict) else {}
                first = timing.get("firstToken")
                done = timing.get("completed") or timing.get("streamed")
                if isinstance(first, (int, float)) and isinstance(done, (int, float)) and created_ms:
                    ttft = max(0, int(first) - int(created_ms))
                    decode = max(0, int(done) - int(first))
                    ev["timed"] = 1
                    ev["ttft_ms"] = ttft
                    ev["decode_ms"] = decode
                    ev["decode_out"] = ev["output"]
                    ev["decode_n"] = 1
                _apply_price(ev)
                events.append(ev)
        except sqlite3.Error:
            pass
    return events


def _hermes_events(cutoff: float | None, ids: dict) -> list[dict]:
    """Hermes local per-session/model aggregates (bucketed by last_seen)."""
    events: list[dict] = []
    if HERMES_STATE_DB and os.path.exists(HERMES_STATE_DB):
        try:
            conn = sqlite3.connect(_sqlite_uri(HERMES_STATE_DB), uri=True)
            q = (
                "select session_id, model, billing_provider, billing_mode, api_call_count, "
                "input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, reasoning_tokens, "
                "estimated_cost_usd, actual_cost_usd, first_seen, last_seen from session_model_usage"
            )
            params: tuple = ()
            if cutoff is not None:
                q += " where coalesce(last_seen, first_seen, 0) >= ?"
                params = (cutoff,)
            rows = conn.execute(q, params).fetchall()
            conn.close()
            for row in rows:
                (session_id, model, provider_raw, billing_mode, calls, inp, out, cr, cw, reasoning,
                 est_cost, act_cost, first_seen, last_seen) = row
                ts = float(last_seen or first_seen or 0)
                if ts <= 0:
                    continue
                provider, account = map_provider(str(provider_raw or ""), "hermes", ids)
                ev = _base_event()
                cost = float(act_cost or 0) if (act_cost or 0) > 0 else float(est_cost or 0)
                ev.update({
                    "ts": ts,
                    "agent": "hermes",
                    "provider": provider,
                    "account": account,
                    "model": str(model or "unknown"),
                    "session": str(session_id or ""),
                    "calls": int(calls or 0),
                    "input": int(inp or 0),
                    "output": int(out or 0),
                    "cache_read": int(cr or 0),
                    "cache_write": int(cw or 0),
                    "reasoning": int(reasoning or 0),
                    "cost": cost,
                })
                _apply_price(ev)
                events.append(ev)
        except sqlite3.Error:
            pass
    return events


def _claude_code_events(cutoff: float | None, ids: dict) -> list[dict]:
    """Claude Code project transcripts: one event per assistant usage block."""
    events: list[dict] = []
    root = CLAUDE_PROJECTS_DIR
    if not root or not os.path.isdir(root):
        return events
    for path in sorted(Path(root).rglob("*.jsonl")):
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
            usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
            if not usage:
                continue
            ts = _iso_to_epoch(obj.get("timestamp"))
            if ts <= 0 or (cutoff is not None and ts < cutoff):
                continue
            ev = _base_event()
            ev.update({
                "ts": ts,
                "agent": "claude-code",
                "provider": "anthropic",
                "account": ids["anthropic"],
                "model": str(msg.get("model") or "unknown"),
                "session": str(obj.get("sessionId") or path.stem),
                "calls": 1,
                "input": int(usage.get("input_tokens") or 0),
                "output": int(usage.get("output_tokens") or 0),
                "cache_read": int(usage.get("cache_read_input_tokens") or 0),
                "cache_write": int(usage.get("cache_creation_input_tokens") or 0),
                "cost": 0.0,
            })
            if obj.get("isApiErrorMessage"):
                ev["errors"] = 1
            _apply_price(ev)
            events.append(ev)
    return events


def _codex_events(cutoff: float | None, ids: dict) -> list[dict]:
    """Codex session rollouts: one event per `token_count` (last-usage) record.

    Only `last_token_usage` is summed: `total_token_usage` is cumulative per
    session and would double-count every earlier turn.
    """
    events: list[dict] = []
    root = CODEX_SESSIONS_DIR
    if not root or not os.path.isdir(root):
        return events
    for path in sorted(Path(root).rglob("rollout-*.jsonl")):
        model = "unknown"
        session = path.stem
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
            kind = obj.get("type")
            if kind == "turn_context" and payload.get("model"):
                model = str(payload["model"])
                continue
            if kind == "session_meta" and payload.get("id"):
                session = str(payload["id"])
                continue
            if kind != "event_msg" or payload.get("type") != "token_count":
                continue
            info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
            last = info.get("last_token_usage") if isinstance(info.get("last_token_usage"), dict) else {}
            if not last:
                continue
            ts = _iso_to_epoch(obj.get("timestamp"))
            if ts <= 0 or (cutoff is not None and ts < cutoff):
                continue
            cached = int(last.get("cached_input_tokens") or 0)
            ev = _base_event()
            ev.update({
                "ts": ts,
                "agent": "codex",
                "provider": "codex",
                "account": ids["codex"],
                "model": model,
                "session": session,
                "calls": 1,
                "input": max(0, int(last.get("input_tokens") or 0) - cached),
                "output": int(last.get("output_tokens") or 0),
                "reasoning": int(last.get("reasoning_output_tokens") or 0),
                "cache_read": cached,
                "cost": 0.0,
            })
            _apply_price(ev)
            events.append(ev)
    return events


def load_events(period: str, info: dict, ids: dict) -> list[dict]:
    """All local usage adapters merged. The magpie gateway, when reachable, is
    merged at aggregation time (build_usage), not here."""
    cutoff = None if period == "all" else info["start"]
    events: list[dict] = []
    events.extend(_opencode_events(cutoff, ids))
    events.extend(_hermes_events(cutoff, ids))
    events.extend(_claude_code_events(cutoff, ids))
    events.extend(_codex_events(cutoff, ids))
    return events


def _aggregate(events: list[dict], key_fields: tuple[str, ...]) -> list[dict]:
    buckets: dict[tuple, dict] = {}
    for ev in events:
        key = tuple(ev.get(f) for f in key_fields)
        row = buckets.get(key)
        if row is None:
            row = _empty_totals()
            for f in key_fields:
                row[f] = ev.get(f)
            buckets[key] = row
        _add(row, ev)
    return list(buckets.values())


_AGENT_LABELS = {
    "opencode": "OpenCode", "hermes": "Hermes",
    "claude-code": "Claude Code", "codex": "Codex",
}


def _aggregate_usage(filtered: list[dict], info: dict):
    """(totals, series, agents, models, accounts, session_count) for events."""
    series = []
    for iso, label, _epoch in info["buckets"]:
        row = _empty_totals()
        row["time"] = iso
        row["label"] = label
        series.append(row)
    totals = _empty_totals()
    for ev in filtered:
        _add(totals, ev)
        _add(series[ev["_idx"]], ev)

    agents = []
    for row in _aggregate(filtered, ("agent",)):
        aid = row.get("agent") or "unknown"
        row["id"] = aid
        label = _AGENT_LABELS.get(aid, "")
        row["name"] = (f"{label} · " if label else "") + HOST
        row["icon"] = ""
        agents.append(row)

    models = []
    for row in _aggregate(filtered, ("provider", "account", "model")):
        provider = row.get("provider") or "custom"
        model = row.get("model") or "unknown"
        account = row.get("account") or ""
        row["id"] = f"{provider}/{model} @ {account}"
        row["name"] = model
        row["sub"] = account
        row["icon"] = ""
        models.append(row)

    accounts = []
    for row in _aggregate(filtered, ("provider", "account")):
        provider = row.get("provider") or "custom"
        account = row.get("account") or f"{HOST}/{provider}"
        row["id"] = f"{provider}@{account}"
        row["name"] = account
        row["sub"] = provider
        row["icon"] = ""
        accounts.append(row)

    for group in (agents, models, accounts):
        group.sort(key=lambda r: (-int(r.get("calls") or 0), -float(r.get("cost") or 0.0)))

    session_count = len({e.get("session") for e in filtered if e.get("session")})
    return totals, series, agents, models, accounts, session_count


def _cost_source_counts(events: list[dict]) -> dict:
    counts: dict[str, int] = {}
    for ev in events:
        src = str(ev.get("_cost_source") or "source")
        counts[src] = counts.get(src, 0) + int(ev.get("calls") or 0)
    return counts


def _merge_rows(existing: list, new_rows: list, keyfn) -> list:
    index = {}
    for row in existing:
        if isinstance(row, dict):
            index.setdefault(keyfn(row), row)
    for row in new_rows:
        key = keyfn(row)
        if key in index:
            _add(index[key], row)
        else:
            existing.append(row)
            index[key] = row
    existing.sort(key=lambda r: (-int(r.get("calls") or 0), -float(r.get("cost") or 0.0)))
    return existing


def _merge_into_gateway(gw_usage: dict, agg) -> dict:
    """Add uncovered local aggregates onto a gateway usage payload.

    The gateway stays authoritative for every (provider, model) route it
    reports; local adapters contribute only routes outside that coverage, so
    merged totals never double-count the same traffic.
    """
    totals, series, agents, models, accounts, session_count = agg
    usage = dict(gw_usage)
    for field in FIELDS:
        base = usage.get(field)
        usage[field] = (float(base or 0.0) if field == "cost" else int(base or 0)) + totals[field]

    gw_series = usage.get("series") if isinstance(usage.get("series"), list) else []
    if len(gw_series) == len(series):
        for dst, src in zip(gw_series, series):
            if isinstance(dst, dict):
                _add(dst, src)
    else:
        by_time = {str(r.get("time")): r for r in gw_series if isinstance(r, dict)}
        for src in series:
            dst = by_time.get(str(src.get("time")))
            if dst is not None:
                _add(dst, src)
    usage["series"] = gw_series

    usage["agents"] = _merge_rows(
        list(usage.get("agents") or []), agents,
        lambda r: str(r.get("id") or r.get("agent") or ""))
    usage["models"] = _merge_rows(
        list(usage.get("models") or []), models,
        lambda r: (str(r.get("provider") or ""), str(r.get("model") or "")))
    usage["accounts"] = _merge_rows(
        list(usage.get("accounts") or []), accounts,
        lambda r: (str(r.get("provider") or ""), str(r.get("account") or r.get("name") or "")))
    usage["sessionCount"] = int(usage.get("sessionCount") or 0) + session_count
    return usage


def build_usage(period: str, now: float, ids: dict, gw_usage: dict | None = None) -> dict:
    if period == "all":
        # First get the earliest timestamp so weekly buckets cover the full local history.
        probe = load_events("all", {"start": 0.0}, ids)
        earliest = min((e["ts"] for e in probe), default=None)
        info = period_bounds("all", now, earliest)
        events = probe
    else:
        info = period_bounds(period, now)
        events = load_events(period, info, ids)
    # Filter by period bounds (also applies to all: no lower cutoff beyond its start).
    filtered = []
    for ev in events:
        idx = _bucket_index(ev["ts"], period, info, now)
        if idx is None:
            continue
        ev["_idx"] = idx
        filtered.append(ev)

    if gw_usage is not None:
        gw_models = gw_usage.get("models") if isinstance(gw_usage.get("models"), list) else []
        coverage = {
            _coverage_key(str(m.get("provider") or ""), str(m.get("model") or ""))
            for m in gw_models if isinstance(m, dict)
        }
        uncovered = [
            ev for ev in filtered
            if _coverage_key(str(ev.get("provider") or ""), str(ev.get("model") or "")) not in coverage
        ]
        usage = _merge_into_gateway(gw_usage, _aggregate_usage(uncovered, info))
        return {"usage": usage, "_cost_sources": _cost_source_counts(uncovered)}

    totals, series, agents, models, accounts, session_count = _aggregate_usage(filtered, info)
    return {
        "usage": {
            "period": period,
            "since": info["since"],
            "bucket": info["bucket"],
            "series": series,
            "sessionCount": session_count,
            **totals,
            "agents": agents,
            "models": models,
            "accounts": accounts,
            "path": f"local:{HOST}",
        },
        "_cost_sources": _cost_source_counts(filtered),
    }


# ------------------------------------------------------- local Anthropic quota --

def _anthropic_cache_read():
    try:
        d = json.load(open(ANTHROPIC_CACHE_FILE))
        if time.time() - float(d.get("ts") or 0) < ANTHROPIC_CACHE_AFTER:
            return d.get("entry")
    except Exception:
        pass
    return None


def _anthropic_cache_write(entry) -> None:
    try:
        os.makedirs(os.path.dirname(ANTHROPIC_CACHE_FILE), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(ANTHROPIC_CACHE_FILE))
        try:
            with os.fdopen(fd, "w") as f:
                json.dump({"ts": time.time(), "entry": entry}, f)
            os.replace(tmp, ANTHROPIC_CACHE_FILE)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
    except Exception:
        pass


def _anthropic_write_back(path: str, raw: bytes, updates: dict) -> bool:
    try:
        cur = open(path, "rb").read()
        if cur != raw:
            return False
        d = json.loads(cur.decode())
        c = d.get("claudeAiOauth")
        if not isinstance(c, dict):
            return False
        c.update(updates)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(d, f, indent=2)
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        return True
    except Exception:
        return False


def _anthropic_refresh(cred: dict) -> dict:
    body = {
        "grant_type": "refresh_token",
        "refresh_token": cred.get("refreshToken") or "",
        "client_id": ANTHROPIC_CLIENT_ID,
    }
    scopes = cred.get("scopes") or []
    if scopes:
        body["scope"] = " ".join(scopes)
    req = urllib.request.Request(
        ANTHROPIC_TOKEN_URL, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "aiusage-local"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.load(resp)


def _anthropic_usage(token: str) -> dict:
    req = urllib.request.Request(
        ANTHROPIC_USAGE_URL,
        headers={
            "Authorization": "Bearer " + token,
            "anthropic-version": "2023-06-01",
            "User-Agent": "aiusage-local",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.load(resp)


def _anthropic_entry(usage: dict, user: str, plan: str) -> dict:
    windows = []
    names = {"session": "5 hours", "weekly_all": "7 days"}
    for lim in usage.get("limits") or []:
        if not isinstance(lim, dict):
            continue
        pct = lim.get("percent_precise")
        if pct is None:
            pct = lim.get("percent")
        if pct is None:
            continue
        kind = lim.get("kind") or ""
        name = names.get(kind)
        if name is None and kind == "weekly_scoped":
            scope = lim.get("scope") or {}
            label = (((scope.get("model") or {}).get("display_name")) or scope.get("surface")
                     or lim.get("scope_key") or "")
            name = f"7 days · {label}" if label else "7 days (scoped)"
        if name is None:
            name = kind or "window"
        windows.append({"name": name, "used": float(pct), "resetsAt": lim.get("resets_at")})
    if not windows:
        for key, name in (("five_hour", "5 hours"), ("seven_day", "7 days")):
            w = usage.get(key) or {}
            pct = w.get("utilization_precise")
            if pct is None:
                pct = w.get("utilization")
            if pct is None:
                continue
            windows.append({"name": name, "used": float(pct), "resetsAt": w.get("resets_at")})
    return {
        "provider": "anthropic-oauth",
        "name": "Anthropic",
        "kind": "subscription",
        "plan": plan or None,
        "user": user,
        "windows": windows,
    }


def local_anthropic_quota(ids: dict) -> dict | None:
    if os.environ.get("ANTHROPIC_USAGE_DISABLE", "") not in ("", "0"):
        return None
    user = ids["anthropic"]
    plan = ""
    try:
        cj = _read_json(CLAUDE_JSON)
        if isinstance(cj, dict):
            plan = str((cj.get("oauthAccount") or {}).get("organizationType") or "")
            cred_plan = _read_json(CLAUDE_CREDENTIALS)
            if isinstance(cred_plan, dict):
                plan = str((cred_plan.get("claudeAiOauth") or {}).get("subscriptionType") or plan)
    except Exception:
        pass
    cached = _anthropic_cache_read()
    if cached is not None:
        if isinstance(cached, dict):
            cached["user"] = user
            cached["plan"] = plan or None
        return cached

    def err_entry(msg: str) -> dict:
        return {"provider": "anthropic-oauth", "name": "Anthropic", "kind": "subscription",
                "plan": plan or None, "user": user, "windows": [], "error": msg}

    try:
        raw = open(CLAUDE_CREDENTIALS, "rb").read()
    except FileNotFoundError:
        return None
    except Exception as exc:
        return err_entry(f"credentials unreadable ({exc})")
    try:
        cred = json.loads(raw.decode()).get("claudeAiOauth")
    except Exception:
        return err_entry("credentials file is not valid JSON")
    if not isinstance(cred, dict) or not cred.get("accessToken"):
        return None

    def refresh_and_retry_usage(token: str):
        try:
            tok = _anthropic_refresh(cred)
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = (json.loads(exc.read().decode()).get("error") or {}).get("message", "")
            except Exception:
                pass
            return None, err_entry(f"auth expired ({detail or 'HTTP %d' % exc.code}) · run claude to re-authenticate")
        except Exception as exc:
            return None, err_entry(f"token refresh failed ({exc})")
        new_token = tok.get("access_token") or token
        updates = {"accessToken": new_token}
        if tok.get("refresh_token"):
            updates["refreshToken"] = tok["refresh_token"]
        if tok.get("expires_in"):
            updates["expiresAt"] = int(time.time() * 1000) + int(tok["expires_in"]) * 1000
        if tok.get("scope"):
            updates["scopes"] = tok["scope"].split()
        _anthropic_write_back(CLAUDE_CREDENTIALS, raw, updates)
        try:
            return _anthropic_usage(new_token), None
        except Exception as exc:
            return None, err_entry(f"usage fetch failed ({exc})")

    token = cred.get("accessToken") or ""
    try:
        expires_at = float(cred.get("expiresAt") or 0) / 1000.0
    except (TypeError, ValueError):
        expires_at = 0.0
    if expires_at and expires_at <= time.time():
        usage, err = refresh_and_retry_usage(token)
        if err:
            return err
    else:
        try:
            usage = _anthropic_usage(token)
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and cred.get("refreshToken"):
                usage, err = refresh_and_retry_usage(token)
                if err:
                    return err
            elif exc.code == 429:
                return err_entry("usage rate-limited (HTTP 429), cached retry later")
            else:
                return err_entry(f"usage endpoint HTTP {exc.code}")
        except Exception as exc:
            return err_entry(f"usage fetch failed ({exc})")
    entry = _anthropic_entry(usage, user, plan)
    return entry


def get_anthropic_entry(ids: dict) -> dict | None:
    if os.environ.get("ANTHROPIC_USAGE_DISABLE", "") not in ("", "0"):
        return None
    # Serialize cache fill across the four parallel --period invocations.
    os.makedirs(os.path.dirname(ANTHROPIC_CACHE_FILE), exist_ok=True)
    lock_path = ANTHROPIC_CACHE_FILE + ".lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        cached = _anthropic_cache_read()
        if cached is not None:
            if isinstance(cached, dict):
                cached["user"] = ids["anthropic"]
            return cached
        entry = local_anthropic_quota(ids)
        if entry is not None:
            _anthropic_cache_write(entry)
        return entry
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _cache_read_from(path: str):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            d = json.load(handle)
        if time.time() - float(d.get("ts") or 0) < ANTHROPIC_CACHE_AFTER:
            return d.get("entry")
    except Exception:
        pass
    return None


def _cache_write_to(path: str, entry) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"ts": time.time(), "entry": entry}, handle)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
    except Exception:
        pass


def _cached_entry(cache_file: str, produce):
    """Serialize a quota fetch across the four parallel --period processes."""
    os.makedirs(os.path.dirname(cache_file), exist_ok=True)
    lock_path = cache_file + ".lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        cached = _cache_read_from(cache_file)
        if cached is not None:
            return cached
        entry = produce()
        if entry is not None:
            _cache_write_to(cache_file, entry)
        return entry
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


# ------------------------------------------------------ local Codex quota --

def _codex_credentials(ids: dict) -> tuple[str, str, str, str] | None:
    """Return (token, account_id, base_url, residency) from local logins."""
    auth = _read_json(HERMES_AUTH)
    if isinstance(auth, dict):
        for entry in _entries_for(auth, "openai-codex"):
            token = str(entry.get("access_token") or entry.get("token") or "")
            if not token:
                continue
            claims = _jwt_claims(token)
            acct = claims.get("https://api.openai.com/auth") if isinstance(claims.get("https://api.openai.com/auth"), dict) else {}
            account_id = str(entry.get("account_id") or acct.get("chatgpt_account_id") or "")
            residency = str(acct.get("chatgpt_data_residency") or acct.get("chatgpt_compute_residency") or "")
            base_url = str(entry.get("base_url") or "https://chatgpt.com/backend-api/codex")
            return token, account_id, base_url, residency
    if CODEX_AUTH:
        ca = _read_json(CODEX_AUTH)
        if isinstance(ca, dict):
            tok_obj = ca.get("tokens") if isinstance(ca.get("tokens"), dict) else {}
            token = str(tok_obj.get("access_token") or tok_obj.get("accessToken") or "")
            if token:
                claims = _jwt_claims(token)
                acct = claims.get("https://api.openai.com/auth") if isinstance(claims.get("https://api.openai.com/auth"), dict) else {}
                account_id = str(tok_obj.get("account_id") or acct.get("chatgpt_account_id") or "")
                residency = str(acct.get("chatgpt_data_residency") or acct.get("chatgpt_compute_residency") or "")
                return token, account_id, "https://chatgpt.com/backend-api/codex", residency
    return None


def _codex_usage_url(base_url: str) -> str:
    explicit = os.environ.get("CODEX_USAGE_URL", "").strip()
    if explicit:
        return explicit
    normalized = (base_url or "").strip().rstrip("/").removesuffix("/codex") or "https://chatgpt.com/backend-api"
    prefix = normalized + ("/wham" if "/backend-api" in normalized else "/api/codex")
    return prefix + "/usage"


def _iso_from_epoch(value) -> str | None:
    try:
        if isinstance(value, (int, float)):
            return dt.datetime.fromtimestamp(float(value), tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if isinstance(value, str) and value.strip():
            return value
    except Exception:
        pass
    return None


def _codex_entry_from_usage(payload: dict, user: str, fallback_plan: str = "") -> dict:
    rate_limit = payload.get("rate_limit") if isinstance(payload.get("rate_limit"), dict) else {}
    windows = []
    labels_by_seconds = {18000: "5 hours", 604800: "7 days"}
    for key, fallback in (("primary_window", "5 hours"), ("secondary_window", "7 days")):
        w = rate_limit.get(key)
        if not isinstance(w, dict):
            continue
        used = w.get("used_percent")
        if used is None:
            continue
        secs = w.get("limit_window_seconds")
        try:
            label = labels_by_seconds.get(int(secs), fallback) if secs is not None else fallback
        except (TypeError, ValueError):
            label = fallback
        windows.append({
            "name": label,
            "used": float(used),
            "resetsAt": _iso_from_epoch(w.get("reset_at")),
        })
    plan = str(payload.get("plan_type") or fallback_plan or "") or None
    return {
        "provider": "codex",
        "name": "Codex",
        "kind": "subscription",
        "plan": plan,
        "user": user,
        "windows": windows,
    }


def local_codex_quota(ids: dict) -> dict | None:
    if os.environ.get("CODEX_USAGE_DISABLE", "") not in ("", "0"):
        return None
    creds = _codex_credentials(ids)
    user = ids["codex"]

    def err_entry(msg: str) -> dict:
        return {"provider": "codex", "name": "Codex", "kind": "subscription",
                "plan": ids.get("codex_plan") or None, "user": user, "windows": [], "error": msg}

    def produce():
        if creds is None:
            return None
        token, account_id, base_url, residency = creds
        headers = {
            "Authorization": "Bearer " + token,
            "Accept": "application/json",
            "User-Agent": "codex_cli_rs/0.0.0",
            "originator": "codex_cli_rs",
        }
        if account_id:
            headers["ChatGPT-Account-ID"] = account_id
        if residency:
            headers["x-openai-internal-codex-residency"] = residency
        try:
            req = urllib.request.Request(_codex_usage_url(base_url), headers=headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                payload = json.load(resp)
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                return err_entry("codex auth expired · sign in again")
            if exc.code == 429:
                return err_entry("codex usage rate-limited (HTTP 429)")
            return err_entry(f"codex usage endpoint HTTP {exc.code}")
        except Exception as exc:
            return err_entry(f"codex usage fetch failed ({exc})")
        if not isinstance(payload, dict):
            return err_entry("codex usage response was not JSON")
        return _codex_entry_from_usage(payload, user, ids.get("codex_plan") or "")

    if creds is None:
        return None
    entry = _cached_entry(CODEX_CACHE_FILE, produce)
    if isinstance(entry, dict):
        entry["user"] = user
    return entry


def get_codex_entry(ids: dict) -> dict | None:
    if os.environ.get("CODEX_USAGE_DISABLE", "") not in ("", "0"):
        return None
    return local_codex_quota(ids)


# ------------------------------------------------------ local magpie gateway --

def _gateway_get(path: str, timeout: float):
    if not MAGPIE_GATEWAY or os.environ.get("KAIUSAGE_LOCAL_GATEWAY_DISABLE", "") not in ("", "0"):
        return None
    try:
        req = urllib.request.Request(MAGPIE_GATEWAY + path, headers={"Accept": "application/json", "User-Agent": "aiusage-local"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.load(resp)
    except Exception:
        return None


def gateway_usage(period: str) -> dict | None:
    data = _gateway_get(f"/v1/magpie/usage?period={urllib.parse.quote(period)}", LOCAL_GATEWAY_TIMEOUT)
    if not isinstance(data, dict):
        return None
    if isinstance(data.get("usage"), dict):
        data = data["usage"]
    if "calls" not in data or "series" not in data:
        return None
    return data


def gateway_quotas() -> list | None:
    data = _gateway_get("/v1/magpie/quotas", LOCAL_GATEWAY_TIMEOUT)
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        return data["data"]
    if isinstance(data, list):
        return data
    return None


def groups_from_quotas(quotas: list) -> list:
    groups = []
    for q in quotas:
        if not isinstance(q, dict):
            continue
        windows = q.get("windows") if isinstance(q.get("windows"), list) else []
        gw = []
        worst = 0.0
        for w in windows:
            if not isinstance(w, dict):
                continue
            used = w.get("used")
            if used is None and w.get("remaining") is not None:
                try:
                    used = 100.0 - float(w["remaining"])
                except (TypeError, ValueError):
                    used = None
            if used is None:
                continue
            used = float(used)
            worst = max(worst, used)
            gw.append({
                "window": w.get("name") or w.get("window") or "window",
                "used": used,
                "display": w.get("display"),
                "resetsAt": w.get("resetsAt") or w.get("resets_at"),
            })
        if gw:
            user = str(q.get("user") or "")
            label = f"{q.get('name') or q.get('provider') or 'account'} {user}".strip()
            groups.append({
                "label": label,
                "provider": q.get("provider") or "",
                "kind": q.get("kind"),
                "windows": gw,
                "worst": worst,
            })
    return groups


# ---------------------------------------------------------- local agy quota --

def _agy_scope(ids: dict) -> str:
    scope = ""
    try:
        with open(AGY_SCOPE_FILE, "r", encoding="utf-8") as handle:
            scope = handle.read().strip()
    except Exception:
        pass
    if not scope:
        scope = "account"
    scope = re.sub(r"[^A-Za-z0-9._-]+", "_", scope)[:64]
    return f"{ids['host']}/agy/{scope}"


def _agy_windows_from_json(payload: dict) -> list[dict]:
    """Map `agy usage --json` command.data.groups[].buckets[] to KAIUSAGE windows."""
    data = payload
    if isinstance(payload.get("command"), dict) and isinstance(payload["command"].get("data"), dict):
        data = payload["command"]["data"]
    groups = data.get("groups") if isinstance(data, dict) else None
    window_names = {
        "weekly": "7 days", "7d": "7 days", "7 days": "7 days",
        "5h": "5 hours", "5 hours": "5 hours", "session": "5 hours",
        "daily": "1 day", "day": "1 day", "monthly": "30 days", "month": "30 days",
    }
    out: list[dict] = []
    if not isinstance(groups, list):
        return out
    for group in groups:
        if not isinstance(group, dict):
            continue
        name = str(group.get("name") or "agy")
        buckets = group.get("buckets") if isinstance(group.get("buckets"), list) else []
        windows = []
        for b in buckets:
            if not isinstance(b, dict):
                continue
            used = b.get("used")
            if used is None:
                frac = b.get("remaining_fraction")
                if frac is None:
                    frac = b.get("used_fraction")
                    if frac is not None:
                        try:
                            used = float(frac) * 100.0
                        except (TypeError, ValueError):
                            used = None
                else:
                    try:
                        used = (1.0 - float(frac)) * 100.0
                    except (TypeError, ValueError):
                        used = None
            if used is None:
                continue
            raw_window = str(b.get("window") or b.get("id") or "").strip()
            label = window_names.get(raw_window.lower(), raw_window or str(b.get("name") or "window"))
            windows.append({
                "name": label,
                "used": max(0.0, min(100.0, float(used))),
                "resetsAt": b.get("reset_time") or b.get("resetsAt"),
            })
        if windows:
            out.append({"name": f"agy {name}", "windows": windows})
    return out


def local_agy_quotas(ids: dict) -> list[dict]:
    if os.environ.get("AGY_USAGE_DISABLE", "") not in ("", "0"):
        return []
    binary = AGY_BIN or shutil.which("agy") or ""
    user = _agy_scope(ids)

    def err_entry(msg: str) -> dict:
        return {"provider": "agy", "name": "agy", "kind": "subscription", "plan": None,
                "user": user, "windows": [], "error": msg}

    def produce():
        if not binary or not os.path.exists(binary):
            return []
        try:
            done = subprocess.run([binary, "usage", "--json"], capture_output=True, text=True,
                                  timeout=AGY_USAGE_TIMEOUT)
        except subprocess.TimeoutExpired:
            return [err_entry("agy usage timed out")]
        except Exception as exc:
            return [err_entry(f"agy usage failed ({exc})")]
        if done.returncode != 0:
            detail = " ".join((done.stderr or done.stdout or "").split())[-160:]
            return [err_entry(f"agy usage exited {done.returncode}" + (f": {detail}" if detail else ""))]
        try:
            payload = json.loads(done.stdout)
        except Exception:
            return [err_entry("agy usage returned malformed JSON")]
        mapped = _agy_windows_from_json(payload)
        out = []
        for item in mapped:
            out.append({
                "provider": "agy",
                "name": item["name"],
                "kind": "subscription",
                "plan": None,
                "user": user,
                "windows": item["windows"],
            })
        return out

    if not binary or not os.path.exists(binary):
        return []
    cached = _cached_entry(AGY_CACHE_FILE, produce)
    if not isinstance(cached, list):
        return []
    for entry in cached:
        if isinstance(entry, dict):
            entry["user"] = user
    return cached


def _quota_family_present(quotas: list, family: str) -> bool:
    for q in quotas:
        if not isinstance(q, dict):
            continue
        prov = str(q.get("provider") or "").lower()
        if family == "anthropic" and "anthropic" in prov:
            return True
        if family == "codex" and ("codex" in prov or prov == "openai-codex"):
            return True
        if family == "agy" and prov == "agy":
            return True
    return False


def build_quotas(ids: dict, gateway_list: list | None = None) -> tuple[list, list, list]:
    quotas: list = []
    if gateway_list is not None:
        quotas.extend(q for q in gateway_list if isinstance(q, dict))
        # Gateway lists most subscriptions; add local OAuth logins only when the
        # gateway did not already surface that provider family (e.g. a local Claude
        # or Codex login that bypasses the gateway).
        if not _quota_family_present(quotas, "anthropic"):
            ae = get_anthropic_entry(ids)
            if ae is not None:
                quotas.append(ae)
        if not _quota_family_present(quotas, "codex"):
            ce = get_codex_entry(ids)
            if ce is not None:
                quotas.append(ce)
        if not _quota_family_present(quotas, "agy"):
            quotas.extend(local_agy_quotas(ids))
    else:
        ae = get_anthropic_entry(ids)
        if ae is not None:
            quotas.append(ae)
        ce = get_codex_entry(ids)
        if ce is not None:
            quotas.append(ce)
        quotas.extend(local_agy_quotas(ids))
    groups = groups_from_quotas(quotas)
    notes = []
    for q in quotas:
        if isinstance(q, dict) and q.get("error"):
            notes.append(f"{q.get('provider')}: {q.get('error')}")
    return quotas, groups, notes


def build_snapshot(period: str, now: float, ids: dict) -> dict:
    # Merge, don't choose: the gateway (when reachable) is authoritative for
    # the routes it reports, local adapters add every route it does not cover.
    # With no gateway the local adapters + dep-free pricing stand alone.
    gw_usage = gateway_usage(period)
    pack = build_usage(period, now, ids, gw_usage=gw_usage)
    quotas, groups, notes = build_quotas(ids, gateway_quotas() if gw_usage is not None else None)
    sources = pack.get("_cost_sources") or {}
    if sources:
        bits = ", ".join(f"{k}={int(v):,}" for k, v in sorted(sources.items()))
        origin = "local routes merged over gateway" if gw_usage is not None else "local"
        notes.append(f"cost sources ({origin}, calls): {bits}")
    return {"usage": pack["usage"], "quotas": quotas, "groups": groups, "notes": notes}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true", help="emit merged snapshot JSON (the aiusage contract)")
    ap.add_argument("--period", choices=["today", "7d", "30d", "all"], default="today")
    ap.add_argument("--now", type=float, default=None, help="test hook: epoch seconds")
    args = ap.parse_args(argv)
    now = time.time() if args.now is None else args.now
    ids = load_identities()
    try:
        snap = build_snapshot(args.period, now, ids)
        sys.stdout.write(json.dumps(snap, ensure_ascii=False, separators=(",", ":")) + "\n")
        return 0
    except Exception as exc:  # noqa: BLE001 - KAIUSAGE shows the refusal honestly
        print(f"local_aiusage: {' '.join(str(exc).split())[:300]}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
