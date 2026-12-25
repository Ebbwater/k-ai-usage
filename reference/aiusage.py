#!/usr/bin/env python3
"""aiusage — standalone AI usage + quota board for a tracker host.

Reads the live magpie gateway over HTTP and prints one compact panel: today's
tokens / calls / cost, the busiest agents and models, and every subscription
window sorted worst-first with reset countdowns. The claude CLI's OAuth login
is read in place (~/.claude/.credentials.json -> Anthropic usage endpoint);
an expired access token is refreshed exactly as the CLI does, with a guarded
atomic write-back (see the anthropic oauth section). Tokens are never printed.

  aiusage                 one-shot panel
  aiusage --watch         repaint in place every 15s (Ctrl-C exits)
  aiusage --period 7d     today (default) | 7d | 30d | all
  aiusage --metric tokens chart series: calls (default) | tokens | cache | errors | cost
  aiusage --json          merged raw JSON for scripts
  aiusage --no-color      plain text (colour is auto-off when stdout is not a tty)

Stdlib only. Data sources: GET /v1/magpie/usage, GET /v1/magpie/quotas,
~/.hermes/state.db (hermes-direct), api.anthropic.com/api/oauth/usage
(claude OAuth subscription account).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import signal
import sys
import time
import sqlite3
import tempfile
import threading
import urllib.error
import urllib.request

GATEWAY = os.environ.get("MAGPIE_GATEWAY", "http://127.0.0.1:3425").rstrip("/")
QUOTA_REFRESH_AFTER = 120.0  # seconds before asking magpie to re-probe providers
MAX_QUOTA_LINES = 16


# ---------------------------------------------------------------- terminal ---
class Paint:
    def __init__(self, enabled: bool) -> None:
        self.on = enabled

    def _w(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.on else text

    def bold(self, text: str) -> str:
        return self._w("1", text)

    def dim(self, text: str) -> str:
        return self._w("2", text)

    def green(self, text: str) -> str:
        return self._w("32", text)

    def yellow(self, text: str) -> str:
        return self._w("33", text)

    def red(self, text: str) -> str:
        return self._w("31", text)


# ------------------------------------------------------------------- fetch ---
class GatewayError(RuntimeError):
    pass


def get_json(path: str, timeout: float = 30.0):
    try:
        with urllib.request.urlopen(GATEWAY + path, timeout=timeout) as resp:
            return json.load(resp)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise GatewayError(f"{GATEWAY}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise GatewayError(f"{GATEWAY}: bad JSON ({exc})") from exc


def fetch_usage(period: str) -> dict:
    return get_json(f"/v1/magpie/usage?period={period}")


def fetch_quotas(refresh: bool) -> list:
    return get_json("/v1/magpie/quotas" + ("?refresh=1" if refresh else "")).get("data") or []


# ------------------------------------------------------------------ format ---
def human(n) -> str:
    n = float(n or 0)
    if abs(n) >= 1e9:
        return f"{n / 1e9:.2f}B"
    if abs(n) >= 1e6:
        return f"{n / 1e6:.1f}M"
    if abs(n) >= 1e3:
        return f"{n / 1e3:.1f}K"
    return f"{int(n)}"


def money(n) -> str:
    n = float(n or 0)
    return f"${n:,.2f}" if abs(n) >= 0.01 else f"${n:.4f}"


def bar(frac: float, width: int) -> str:
    frac = max(0.0, min(1.0, frac))
    filled = int(round(frac * width))
    return "█" * filled + "░" * (width - filled)


def until(iso) -> str:
    if not iso:
        return "—"
    try:
        when = dt.datetime.fromisoformat(str(iso))
    except ValueError:
        return "—"
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone.utc)
    secs = (when - dt.datetime.now(dt.timezone.utc)).total_seconds()
    if secs <= 0:
        return "now"
    mins = int(secs // 60)
    if mins < 60:
        return f"{mins}m"
    hours = mins // 60
    if hours < 24:
        return f"{hours}h{mins % 60:02d}"
    return f"{hours // 24}d{hours % 24}h"


def shorten(text, width: int) -> str:
    text = "" if text is None else str(text)
    if width <= 0:
        return ""
    return text if len(text) <= width else text[: width - 1] + "…"


def account_tag(entry: dict) -> str:
    user = entry.get("user") or ""
    if not user:
        return ""
    if "…" in user or "..." in user:
        return user.replace("...", "…")
    if "@" in user:
        return shorten(user.split("@", 1)[0], 14)
    return shorten(user, 10)


def quota_groups(quotas: list) -> tuple[list[dict], list[str]]:
    """Group windows by subscription account, worst window first, plus error notes."""
    groups: list[dict] = []
    notes: list[str] = []
    for entry in quotas:
        label = entry.get("name") or entry.get("provider") or "?"
        tag = account_tag(entry)
        if tag:
            label = f"{label} {tag}"
        windows = []
        for w in entry.get("windows") or []:
            used = w.get("used")
            if used is None and w.get("remaining") is not None:
                used = 100 - float(w["remaining"])
            windows.append(
                {
                    "window": w.get("name") or "window",
                    "used": None if used is None else float(used),
                    "display": w.get("display"),
                    "resetsAt": w.get("resetsAt") or entry.get("until"),
                }
            )
        if not windows:
            err = entry.get("error")
            if err:
                notes.append(f"{entry.get('provider')}: {err}")
            continue
        windows.sort(key=lambda w: -(w["used"] if w["used"] is not None else -1))
        groups.append(
            {
                "label": label,
                "provider": entry.get("provider"),
                "kind": entry.get("kind"),
                "windows": windows,
                "worst": windows[0]["used"],
            }
        )
    groups.sort(key=lambda g: -(g["worst"] if g["worst"] is not None else -1))
    return groups, notes


# ------------------------------------------------------- commandcode alpha --
# Magpie does not emit the CommandCode monthly (Credits) reset today, so the
# board fetches it pane-side: GET /alpha/billing/subscriptions ->
# currentPeriodStart/End. Background thread, cached 10 minutes (the endpoint
# is slow, 15-20s at times). Keys are read in-place from the CLI's auth.json
# and magpie's providers.json; matched to quota entries by key suffix
# (the "user…DdCv" tails). Keys are never printed.
ALPHA_REFRESH_AFTER = 600.0
_ALPHA_STATE: dict = {}
_ALPHA_LOCK = threading.Lock()
_CC_UA = "Mozilla/5.0 (compatible; web-fetch)"


def collect_commandcode_keys() -> list:
    out: list = []

    def push(key) -> None:
        key = (key or "").strip()
        if len(key) < 8 or any(s == key[-4:] for s, _ in out):
            return
        out.append((key[-4:], key))

    home = os.path.expanduser("~")
    try:
        auth = json.load(open(os.path.join(home, ".commandcode", "auth.json")))
        push(auth.get("apiKey"))
    except Exception:
        pass
    try:
        providers = json.load(open(os.path.join(home, ".config", "magpie", "providers.json")))
        for p in providers.get("providers") or []:
            if p.get("id") != "commandcode":
                continue
            push(p.get("key"))
            for entry in p.get("keys") or []:
                push(entry.get("key"))
    except Exception:
        pass
    return out


def alpha_fetch_one(key: str):
    try:
        req = urllib.request.Request(
            "https://api.commandcode.ai/alpha/billing/subscriptions",
            headers={"Authorization": f"Bearer {key}", "User-Agent": _CC_UA},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.load(resp).get("data") or {}
        end = parse_dt(data.get("currentPeriodEnd"))
        if end is None:
            return None
        return {
            "period_start": parse_dt(data.get("currentPeriodStart")),
            "period_end": end,
            "plan_id": data.get("planId") or "",
        }
    except Exception:
        return None


def alpha_loop() -> None:
    while True:
        m = {}
        for suffix, key in collect_commandcode_keys():
            info = alpha_fetch_one(key)
            if info:
                m[suffix] = info
        with _ALPHA_LOCK:
            _ALPHA_STATE.clear()
            _ALPHA_STATE.update(m)
        time.sleep(ALPHA_REFRESH_AFTER)


def alpha_snapshot() -> dict:
    with _ALPHA_LOCK:
        return dict(_ALPHA_STATE)


def alpha_for_entry(entry: dict, alpha: dict):
    if entry.get("provider") != "commandcode" or not alpha:
        return None
    user = entry.get("user") or ""
    for suffix, info in alpha.items():
        if suffix in user:
            return info
    return None


# ----------------------------------------------------- anthropic oauth ------
# Claude subscription account signed in via OAuth (the claude CLI's stored
# login). Magpie does not surface it, so the board reads
# ~/.claude/.credentials.json in place and calls Anthropic's usage endpoint
# with the stored token. When the access token has expired the board refreshes
# it exactly the way the claude CLI does (platform.claude.com/v1/oauth/token,
# public client id) and writes the rotated tokens back atomically — but only
# if the credentials file is byte-identical to what was read, so a concurrent
# claude session always wins. Tokens are never printed. Set
# ANTHROPIC_USAGE_DISABLE=1 to skip this source; CLAUDE_CREDENTIALS overrides
# the path; ANTHROPIC_TOKEN_URL / ANTHROPIC_USAGE_URL exist for tests.
ANTHROPIC_TOKEN_URL = os.environ.get(
    "ANTHROPIC_TOKEN_URL", "https://platform.claude.com/v1/oauth/token")
ANTHROPIC_USAGE_URL = os.environ.get(
    "ANTHROPIC_USAGE_URL", "https://api.anthropic.com/api/oauth/usage")
# Claude Code's public OAuth client id (from the CLI bundle; no secret needed).
ANTHROPIC_CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
CLAUDE_CREDENTIALS = os.environ.get(
    "CLAUDE_CREDENTIALS", os.path.expanduser("~/.claude/.credentials.json"))
# The usage endpoint is rate-limited (HTTP 429 under bursts), so results are
# cached in-process AND across processes (cache file) for 5 minutes; errors
# are cached too, so a rate-limited stretch does not turn into a request storm.
ANTHROPIC_CACHE_AFTER = 300.0
ANTHROPIC_CACHE_FILE = os.environ.get(
    "ANTHROPIC_CACHE_FILE",
    os.path.join(
        os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"),
        "aiusage", "anthropic-oauth.json"))
_ANT_STATE: dict = {}
_ANT_LOCK = threading.Lock()
_ANT_WINDOW_NAMES = {"session": "5 hours", "weekly_all": "7 days"}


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
        fd, tmp = tempfile.mkstemp(
            dir=os.path.dirname(ANTHROPIC_CACHE_FILE))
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


def anthropic_disabled() -> bool:
    return os.environ.get("ANTHROPIC_USAGE_DISABLE", "") not in ("", "0")


def _anthropic_email() -> str:
    try:
        d = json.load(open(os.path.expanduser("~/.claude.json")))
        return ((d.get("oauthAccount") or {}).get("emailAddress")) or ""
    except Exception:
        return ""


def _anthropic_write_back(path: str, raw: bytes, updates: dict) -> bool:
    """Atomic credential write-back, guarded: skipped unless the file still
    matches what was read (a running claude session always wins)."""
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
        ANTHROPIC_TOKEN_URL,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "aiusage"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.load(resp)


def _anthropic_usage(token: str) -> dict:
    req = urllib.request.Request(
        ANTHROPIC_USAGE_URL,
        headers={
            "Authorization": "Bearer " + token,
            "anthropic-version": "2023-06-01",
            "User-Agent": "aiusage",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.load(resp)


def anthropic_entry_from_usage(usage: dict, email: str = "") -> dict:
    """Pure mapping: Anthropic usage JSON -> magpie-shaped quota entry.

    Primary source is the normalized `limits` array (kinds: session,
    weekly_all, weekly_scoped); the named five_hour/seven_day windows are a
    fallback. Suffixed scoped names ("7 days · Fable") resolve their window
    span by base name downstream."""
    windows: list = []
    for lim in usage.get("limits") or []:
        if not isinstance(lim, dict):
            continue
        pct = lim.get("percent_precise")
        if pct is None:
            pct = lim.get("percent")
        if pct is None:
            continue
        kind = lim.get("kind") or ""
        name = _ANT_WINDOW_NAMES.get(kind)
        if name is None and kind == "weekly_scoped":
            scope = lim.get("scope") or {}
            label = (
                ((scope.get("model") or {}).get("display_name"))
                or scope.get("surface")
                or lim.get("scope_key")
                or ""
            )
            name = f"7 days · {label}" if label else "7 days (scoped)"
        if name is None:
            name = kind or "window"
        windows.append({
            "name": name,
            "used": float(pct),
            "resetsAt": lim.get("resets_at"),
        })
    if not windows:
        for key, name in (("five_hour", "5 hours"), ("seven_day", "7 days")):
            w = usage.get(key) or {}
            pct = w.get("utilization_precise")
            if pct is None:
                pct = w.get("utilization")
            if pct is None:
                continue
            windows.append({
                "name": name,
                "used": float(pct),
                "resetsAt": w.get("resets_at"),
            })
    return {
        "provider": "anthropic-oauth",
        "name": "Anthropic",
        "user": email or "",
        "plan": None,
        "windows": windows,
    }


def _anthropic_fetch_now():
    """Returns a quota-shaped entry (possibly empty or an error one) or None
    when no claude OAuth login exists here. Never raises."""

    def err_entry(msg: str) -> dict:
        return {
            "provider": "anthropic-oauth",
            "name": "Anthropic",
            "user": "",
            "plan": None,
            "windows": [],
            "error": msg,
        }

    if anthropic_disabled():
        return None
    try:
        raw = open(CLAUDE_CREDENTIALS, "rb").read()
    except FileNotFoundError:
        return None  # no claude login here; stay silent
    except Exception as exc:
        return err_entry(f"credentials unreadable ({exc})")
    try:
        cred = json.loads(raw.decode()).get("claudeAiOauth")
    except Exception:
        return err_entry("credentials file is not valid JSON")
    if not isinstance(cred, dict) or not cred.get("accessToken"):
        return None  # logged out / no oauth account; stay silent

    def refresh_and_retry_usage(token: str):
        """Refresh once (write-back guarded) and retry the usage call.
        Returns (usage_dict, None) or (None, error_entry)."""
        try:
            tok = _anthropic_refresh(cred)
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = (json.loads(exc.read().decode())
                          .get("error") or {}).get("message", "")
            except Exception:
                pass
            return None, err_entry(
                f"auth expired ({detail or 'HTTP %d' % exc.code}) "
                "· run claude to re-authenticate")
        except Exception as exc:
            return None, err_entry(f"token refresh failed ({exc})")
        new_token = tok.get("access_token") or token
        updates = {"accessToken": new_token}
        if tok.get("refresh_token"):
            updates["refreshToken"] = tok["refresh_token"]
        if tok.get("expires_in"):
            updates["expiresAt"] = (
                int(time.time() * 1000) + int(tok["expires_in"]) * 1000)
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
    entry = anthropic_entry_from_usage(usage, _anthropic_email())
    return entry


def fetch_anthropic_entry():
    """Cached anthropic-oauth quota entry; None when not configured.

    Two-tier cache (in-process + cross-process file, 5 min) keeps the
    rate-limited usage endpoint happy across repeated one-shot runs."""
    if anthropic_disabled():
        return None
    now = time.time()
    with _ANT_LOCK:
        st = _ANT_STATE.get("v")
        if st is not None and now - st["ts"] < ANTHROPIC_CACHE_AFTER:
            return st["entry"]
    cached = _anthropic_cache_read()
    if cached is not None:
        with _ANT_LOCK:
            _ANT_STATE["v"] = {"ts": now, "entry": cached}
        return cached
    entry = _anthropic_fetch_now()
    with _ANT_LOCK:
        _ANT_STATE["v"] = {"ts": now, "entry": entry}
    if entry is not None:
        _anthropic_cache_write(entry)
    return entry


# ------------------------------------------------------- hermes direct ------
def fetch_quota_history() -> dict:
    """Per-account/window quota snapshots ({at, left, start?, resetsAt?}), read-only.

    Verified against live parsed quotas: `left` == window `remaining` rounded to
    2 decimals, with identical reset instants (Z vs local notation). Freshness
    varies per account — consumers must apply their own staleness rule."""
    path = os.environ.get(
        "MAGPIE_QUOTA_HISTORY", os.path.expanduser("~/.config/magpie/quota-history.json"))
    try:
        with open(path) as f:
            data = json.load(f)
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    return data


def fetch_balances() -> dict:
    """Credit-balance history per account ({amount, at} entries), read-only.

    Verified against the Credits windows: amount == remaining credit
    (cap − window spend) exactly for both commandcode accounts. A missing or
    corrupt file yields {} — the balances section is simply absent."""
    path = os.environ.get(
        "MAGPIE_BALANCE_HISTORY", os.path.expanduser("~/.config/magpie/balance-history.json"))
    try:
        with open(path) as f:
            data = json.load(f)
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, list)}


def fetch_hermes_direct() -> list:
    """Today's hermes sessions whose billing bypasses magpie (direct
    openai-codex, custom, ...), from ~/.hermes/state.db. Magpie-billed
    rows are excluded (already in the magpie rollup)."""
    path = os.environ.get(
        "HERMES_STATE_DB", os.path.expanduser("~/.hermes/state.db")
    )
    midnight = dt.datetime.now().astimezone().replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            rows = con.execute(
                """
                SELECT COALESCE(s.profile_name, 'default'), sm.model,
                       sm.billing_provider,
                       COALESCE(SUM(sm.api_call_count),0),
                       COALESCE(SUM(sm.input_tokens),0),
                       COALESCE(SUM(sm.output_tokens),0),
                       COUNT(DISTINCT sm.session_id)
                FROM session_model_usage sm
                LEFT JOIN sessions s ON s.id = sm.session_id
                WHERE sm.last_seen >= ?
                  AND (sm.billing_provider IS NULL OR sm.billing_provider != 'magpie')
                  AND sm.model != ''
                GROUP BY 1, 2, 3
                ORDER BY SUM(sm.api_call_count) DESC
                LIMIT 12
                """,
                (midnight.timestamp(),),
            ).fetchall()
        finally:
            con.close()
    except Exception:
        return []
    return [
        {
            "profile": r[0] or "default",
            "model": r[1],
            "provider": r[2] or "",
            "calls": int(r[3] or 0),
            "input": int(r[4] or 0),
            "output": int(r[5] or 0),
            "sessions": int(r[6] or 0),
        }
        for r in rows
    ]


def direct_totals(direct: list) -> tuple:
    return (
        sum(d["calls"] for d in direct),
        sum(d["input"] + d["output"] for d in direct),
    )


def direct_line(d: dict, width: int) -> str:
    provider = d["provider"] or "direct"
    return shorten(
        f"{d['profile']} {d['model']} ({provider}) "
        f"{d['calls']:,}c {human(d['input'] + d['output'])} · {d['sessions']} sess",
        width,
    )


# ------------------------------------------------------------------- model --
def parse_dt(value):
    if not value:
        return None
    try:
        when = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone.utc)
    return when


_SPANS = {
    "5 hours": dt.timedelta(hours=5),
    "Weekly": dt.timedelta(days=7),
    "7 days": dt.timedelta(days=7),
    "Month": dt.timedelta(days=30),
}
_FAR = dt.datetime.max.replace(tzinfo=dt.timezone.utc)


def window_pace(win: dict, now: dt.datetime):
    """(elapsed_frac, pace_ratio, empty_at) or None when not computable.
    Linear pace from window start; empty_at projects 100% exhaustion."""
    reset = win.get("_reset_dt")
    start = win.get("_start_dt")
    used = win.get("used")
    if reset is None or start is None or used is None or reset <= start:
        return None
    span = (reset - start).total_seconds()
    if span <= 0:
        return None
    elapsed = max(0.0, (now - start).total_seconds() / span)
    pace = (used / 100.0) / elapsed if elapsed > 0.01 else 0.0
    empty_at = None
    if used > 0:
        # constant-rate from window start: 100% lands at elapsed*(100/used)
        empty_at = start + (now - start) * (100.0 / used)
    return (min(elapsed, 1.5), pace, empty_at)


def build_accounts(usage: dict, quotas: list, alpha: dict, direct: list) -> tuple:
    """Merge quota entries + usage attribution + hermes-direct into account
    blocks, sorted by severity then runway. Returns (blocks, attention)."""
    now = dt.datetime.now(dt.timezone.utc)
    usage_by_account = {}
    for a in usage.get("accounts") or []:
        usage_by_account[(a.get("provider"), a.get("account"))] = a
    models_by_provider: dict = {}
    for m in usage.get("models") or []:
        agg = models_by_provider.setdefault(
            m.get("provider"), {"calls": 0, "input": 0, "output": 0, "cost": 0.0}
        )
        agg["calls"] += m.get("calls") or 0
        agg["input"] += m.get("input") or 0
        agg["output"] += m.get("output") or 0
        agg["cost"] += m.get("cost") or 0.0

    blocks: list = []
    windowed_by_provider: dict = {}
    balances_pending: list = []

    for entry in quotas:
        provider = entry.get("provider") or ""
        label = entry.get("name") or provider or "?"
        tag = account_tag(entry)
        title = f"{label} {tag}" if tag else label
        user = entry.get("user") or ""
        ainfo = alpha_for_entry(entry, alpha)
        windows = []
        for w in entry.get("windows") or []:
            used = w.get("used")
            if used is None and w.get("remaining") is not None:
                used = 100 - float(w["remaining"])
            resets_at = w.get("resetsAt") or entry.get("until")
            win = {
                "window": w.get("name") or "window",
                "used": None if used is None else float(used),
                "display": w.get("display"),
                "resetsAt": resets_at,
                "_reset_dt": parse_dt(resets_at),
                "_pace": None,
            }
            # window start: holds.since (codex), alpha period (Credits),
            # else reset - nominal span (rolling windows are exact)
            start = None
            holds = w.get("holds") or {}
            if isinstance(holds, dict) and holds.get("since"):
                start = parse_dt(holds.get("since"))
            if win["window"] == "Credits" and ainfo:
                win["resetsAt"] = ainfo["period_end"].isoformat()
                win["_reset_dt"] = ainfo["period_end"]
                start = ainfo.get("period_start")
            if start is None and win["_reset_dt"] is not None:
                # rolling windows (5h/weekly) have exact spans; Month's
                # cycle length is unknown, so no pace from an assumed start.
                # Suffixed names ("7 days · Fable") resolve by base name.
                base = win["window"].split(" · ")[0]
                span = _SPANS.get(base) if base != "Month" else None
                if span:
                    start = win["_reset_dt"] - span
            win["_start_dt"] = start
            win["_pace"] = window_pace(win, now)
            windows.append(win)

        if not windows:
            bal = entry.get("balance")
            if bal:
                balances_pending.append((provider, user, bal))
                continue
            err = entry.get("error")
            blocks.append({
                "key": f"{provider}:{user}",
                "title": title,
                "provider": provider,
                "plan": entry.get("plan"),
                "kind": "error" if err else "empty",
                "windows": [],
                "today": None,
                "balance": None,
                "error": err,
                "rank": 1 if err else 5,
                "runway": _FAR,
            })
            continue

        block = {
            "key": f"{provider}:{user}",
            "title": title,
            "provider": provider,
            "plan": entry.get("plan"),
            "kind": "windowed",
            "windows": windows,
            "today": None,
            "balance": None,
            "error": None,
            "rank": 3,
            "runway": _FAR,
        }
        # today attribution: exact account match wins; else provider-wide
        # models only when this provider has a single windowed block
        acct = usage_by_account.get((provider, user))
        if acct:
            block["today"] = {
                "calls": acct.get("calls") or 0,
                "input": acct.get("input") or 0,
                "output": acct.get("output") or 0,
                "cost": acct.get("cost") or 0.0,
                "direct_calls": 0,
            }
        blocks.append(block)
        windowed_by_provider[provider] = windowed_by_provider.get(provider, 0) + 1

    # provider-wide attribution for single-block providers (commandcode has
    # two accounts sharing model rows without account info -> skip those)
    for block in blocks:
        if block["today"] is None and block["kind"] == "windowed":
            if windowed_by_provider.get(block["provider"], 0) == 1:
                agg = models_by_provider.get(block["provider"])
                if agg:
                    block["today"] = {**agg, "direct_calls": 0}

    # balances attach to their account block when one exists
    leftover_balances = []
    for provider, user, bal in balances_pending:
        hit = next(
            (b for b in blocks if b["provider"] == provider and b["key"] == f"{provider}:{user}"),
            None,
        )
        if hit:
            hit["balance"] = bal
        else:
            leftover_balances.append((provider, user, bal))
    for provider, user, bal in leftover_balances:
        label = "Ollama Cloud" if provider == "ollama-cloud" else provider
        blocks.append({
            "key": f"{provider}:{user}",
            "title": label,
            "provider": provider,
            "plan": None,
            "kind": "balance",
            "windows": [],
            "today": None,
            "balance": bal,
            "error": None,
            "rank": 5,
            "runway": _FAR,
        })

    # hermes direct: opencode-go rows merge into that account's today;
    # everything else is one pseudo-account block (honest attribution limit)
    oc_block = next(
        (b for b in blocks if b["provider"] == "opencode-go" and b["kind"] == "windowed"),
        None,
    )
    direct_rows = []
    for d in direct:
        if d["provider"] == "opencode-go" and oc_block is not None:
            t = oc_block["today"]
            if t is None:
                t = oc_block["today"] = {
                    "calls": 0, "input": 0, "output": 0, "cost": 0.0, "direct_calls": 0
                }
            t["calls"] += d["calls"]
            t["input"] += d["input"]
            t["output"] += d["output"]
            t["direct_calls"] += d["calls"]
        else:
            direct_rows.append(d)
    if direct_rows:
        blocks.append({
            "key": "hermes-direct",
            "title": "hermes direct",
            "provider": "",
            "plan": None,
            "kind": "direct",
            "windows": [],
            "today": None,
            "balance": None,
            "error": None,
            "rank": 4,
            "runway": _FAR,
            "direct_rows": direct_rows,
        })

    attention = []  # (runway, text), sorted at the end
    for block in blocks:
        if block["kind"] == "error" and block.get("error"):
            attention.append((_FAR, f"{block['title']}: {block['error']}"))
            continue
        rank = block["rank"]
        runways = []
        for win in block["windows"]:
            pace = win.get("_pace")
            reset = win.get("_reset_dt")
            if pace:
                _elapsed, pace_ratio, empty_at = pace
                if win["used"] is not None and win["used"] >= 100:
                    rank = min(rank, 0)
                elif empty_at is not None and reset is not None and empty_at < reset - dt.timedelta(hours=6):
                    rank = min(rank, 0)
                    attention.append((
                        empty_at,
                        f"{block['title']} · {win['window']} projected empty "
                        f"{empty_at.strftime('%b %d')} (reset {reset.strftime('%b %d')})",
                    ))
                elif pace_ratio > 1.3:
                    rank = min(rank, 2)
                if empty_at is not None:
                    runways.append(empty_at)
            if reset is not None:
                runways.append(reset)
        block["rank"] = rank
        if runways:
            block["runway"] = min(runways)

    blocks.sort(key=lambda b: (b["rank"], b["runway"], b["title"]))
    attention.sort(key=lambda x: x[0])
    return blocks, [text for _when, text in attention]


# ------------------------------------------------------------------ render --
def ljust(s: str, w: int) -> str:
    return s + " " * max(0, w - len(s))


def rjust(s: str, w: int) -> str:
    return " " * max(0, w - len(s)) + s


def section_header(p: Paint, text: str, width: int, upper: bool = True) -> str:
    t = text.upper() if upper else text
    if width <= len(t) + 1:
        return p.bold(t)
    return p.bold(t) + " " + p.dim("─" * (width - len(t) - 1))


def shorten_styled(line: str, width: int) -> str:
    if visible_len(line) <= width:
        return line
    out = []
    count = 0
    i = 0
    while i < len(line):
        if line[i] == "\033":
            j = line.find("m", i)
            if j < 0:
                break
            out.append(line[i:j + 1])
            i = j + 1
            continue
        if count >= max(0, width - 1):
            break
        out.append(line[i])
        count += 1
        i += 1
    out.append("…")
    if "\033" in line:
        out.append("\033[0m")
    return "".join(out)


def series_values(usage: dict) -> list:
    return [float(b.get("calls") or 0) for b in usage.get("series") or []]


# Eighth-block ramp for fractional bar tops and sparklines (▁ = 1/8 … █ = 8/8).
_EIGHTHS = "▁▂▃▄▅▆▇█"


def bar_chart(p: Paint, values: list, width: int, rows: int,
              partial_value: int | None = None) -> list:
    """Vertical bars with fractional heights: full █ cells plus one eighth-block
    cell on the boundary row, so small bars stay visible and trends read smoothly
    at any height. Columns covering `partial_value` (the in-progress bucket)
    render dim to mark "so far"."""
    if rows <= 0 or len(values) < 2 or width < 8:
        return []
    n = len(values)
    ranges = []
    for i in range(width):
        start = i * n // width
        end = max(start + 1, (i + 1) * n // width)
        ranges.append((start, min(end, n)))
    buckets = [max(values[s:e]) if e > s else 0.0 for s, e in ranges]
    peak = max(buckets)
    if peak <= 0:
        return []
    part_cols = set()
    if partial_value is not None and 0 <= partial_value < n:
        part_cols = {i for i, (s, e) in enumerate(ranges) if s <= partial_value < e}
    heights = [(v / peak) * rows for v in buckets]
    out = []
    for r in range(rows):
        span_top = rows - r  # bottom-up vertical span of this row
        span_bot = span_top - 1
        cells = []
        for i, h in enumerate(heights):
            if h >= span_top:
                cells.append(("█", i))
            elif h > span_bot:
                idx = int((h - span_bot) * 8 + 0.5)
                cells.append((_EIGHTHS[max(1, min(8, idx)) - 1], i))
            else:
                cells.append((" ", i))
        end = len(cells)
        while end > 0 and cells[end - 1][0] == " ":
            end -= 1
        if end == 0:
            out.append("")
            continue
        # emit colour runs (green, dim for the in-progress bucket)
        parts: list = []
        run = ""
        run_dim: bool | None = None
        for ch, i in cells[:end]:
            dim = i in part_cols
            if run_dim is None:
                run_dim = dim
            elif dim != run_dim:
                parts.append((run_dim, run))
                run = ""
                run_dim = dim
            run += ch
        parts.append((run_dim, run))
        out.append("".join(p.dim(s) if d else p.green(s) for d, s in parts))
    return out


def sparkline(p: Paint, values: list) -> str:
    """One-line trend (▁▂▃…█) for layouts where the full chart doesn't fit."""
    if len(values) < 2:
        return ""
    peak = max(values)
    if peak <= 0:
        return ""
    cells = []
    for v in values:
        if v <= 0:
            cells.append(" ")
        else:
            idx = int((v / peak) * 8 + 0.5)
            cells.append(_EIGHTHS[max(1, min(8, idx)) - 1])
    return "".join(cells).rstrip()


def unified_models(usage: dict, direct: list) -> list:
    agg: dict = {}
    order: list = []

    def entry(name):
        if name not in agg:
            agg[name] = {"name": name, "providers": [], "calls": 0, "tok": 0.0,
                         "cost": None, "has_direct": False}
            order.append(name)
        return agg[name]

    for m in usage.get("models") or []:
        e = entry(m.get("model") or "?")
        prov = m.get("provider") or ""
        if prov and prov not in e["providers"]:
            e["providers"].append(prov)
        e["calls"] += m.get("calls") or 0
        e["tok"] += (m.get("input") or 0) + (m.get("output") or 0)
        e["cost"] = (e["cost"] or 0.0) + (m.get("cost") or 0.0)
    for d in direct:
        e = entry(d["model"])
        prov = d["provider"] or "direct"
        if prov not in e["providers"]:
            e["providers"].append(prov)
        e["calls"] += d["calls"]
        e["tok"] += d["input"] + d["output"]
        e["has_direct"] = True
    out = [agg[name] for name in order]
    out.sort(key=lambda e: -e["tok"])
    return out


def model_agg_line(m: dict, width: int) -> str:
    if m["cost"] is None:
        cost_txt = "≈—"
    elif m["has_direct"]:
        cost_txt = f"≈{money(m['cost'])}+"
    else:
        cost_txt = f"≈{money(m['cost'])}"
    name_w = max(14, min(28, width - 46))
    calls_txt = f"{m['calls']:,}c"
    row = (
        f"{ljust(shorten(m['name'], name_w), name_w)} "
        f"{rjust(calls_txt, 8)} {rjust(human(m['tok']), 9)} {rjust(cost_txt, 9)}"
    )
    remaining = width - (visible_len(row) + 1)
    full = "[" + "+".join(m["providers"]) + "]"
    tag = ""
    if full and len(full) <= remaining:
        tag = full
    elif m["providers"]:
        first = f"[{m['providers'][0]}]"
        if len(first) <= remaining:
            tag = first
    return shorten_styled(f"{row} {tag}" if tag else row, width)


def agent_row(p: Paint, a: dict, width: int, extra_calls: int, extra_tok: float, max_calls: int) -> str:
    calls = (a.get("calls") or 0) + extra_calls
    tok = (a.get("input") or 0) + (a.get("output") or 0) + extra_tok
    share = calls / max_calls if max_calls else 0.0
    chart = tone(p, share * 100, bar(share, 10))
    row = (
        f"{ljust(shorten(a.get('id') or '?', 12), 12)} {chart} "
        f"{rjust(f'{calls:,}c', 9)} {rjust(human(tok), 9)} "
        f"{rjust('≈' + money(a.get('cost') or 0), 10)}"
    )
    if extra_calls:
        row += f" (+{extra_calls:,}c direct)"
    return shorten_styled(row, width)


def quota_trend_lines(p: Paint, qhist: dict, width: int, max_rows: int = 4,
                      skip_accounts: set | None = None) -> list:
    """Remaining-% trend per window over the last 30 days (sawtooth = depletion
    cycles and resets). Source verified: `left` == live `remaining`.

    Honesty rules: a window only trends if its newest snapshot is within 72h
    (stale accounts like claude/zcode/qoder are excluded, not drawn from old
    data) and it has at least two daily points inside the window. Ranked
    most-depleted first so runway risk leads; capped to keep the column sane.

    `skip_accounts` suppresses credit windows that duplicate the balances
    section — verified 2026-12-18 for both commandcode accounts: Credits
    `left` == balance/cap×100 (cap $70) within $0.054 worst-case daily diff
    across the full 30-day window with no coverage gaps, i.e. the same credit
    dollars in different units; BALANCES carries them in dollars. Non-credit
    windows of those accounts (5 hours, Weekly) are separate quotas and stay."""
    if not qhist:
        return []
    now = dt.datetime.now().astimezone()
    cutoff = now - dt.timedelta(days=30)
    fresh_cutoff = now - dt.timedelta(hours=72)
    rows_out = []
    for acct, wins in qhist.items():
        if not isinstance(wins, dict):
            continue
        for wname, hist in wins.items():
            if not isinstance(hist, list) or not hist:
                continue
            if skip_accounts and acct in skip_accounts \
                    and "credit" in str(wname).lower():
                continue  # duplicates the balances section (verified redundant)
            parsed = []
            for e in hist:
                if not isinstance(e, dict):
                    continue
                left = e.get("left")
                at = e.get("at")
                if not isinstance(left, (int, float)) or isinstance(left, bool) or not at:
                    continue
                try:
                    when = dt.datetime.fromisoformat(str(at).replace("Z", "+00:00"))
                except ValueError:
                    continue
                if when.tzinfo is None:
                    when = when.replace(tzinfo=dt.timezone.utc)
                parsed.append((when, float(left)))
            if not parsed:
                continue
            parsed.sort(key=lambda x: x[0])
            newest = parsed[-1][0]
            if newest < fresh_cutoff:
                continue  # stale history: not a current trend
            daily: dict = {}
            for when, left in parsed:
                if when >= cutoff:
                    daily[when.astimezone().date()] = left
            if len(daily) < 2:
                continue
            vals = [daily[d] for d in sorted(daily)]
            rows_out.append((f"{acct} · {wname}", vals[-1], vals))
    if not rows_out:
        return []
    rows_out.sort(key=lambda r: r[1])  # most depleted first
    out = [section_header(p, "quota trends · 30d", width)]
    for label, cur, vals in rows_out[:max_rows]:
        row = f"{ljust(shorten(label, 26), 26)} {rjust(f'{cur:.0f}%', 5)}"
        spark = sparkline(p, vals)
        if spark:
            row += " " + p.green(spark)
        out.append(shorten_styled(row, width))
    return out


def balance_accounts(balances: dict) -> list:
    """Eligible (acct, current_balance, daily_vals) rows for the balances section.

    Source verified: amount == remaining credit (cap − Credits-window spend).
    Accounts with no in-window entries or an all-zero window are skipped — a
    flat $0 line is noise, and zero balances already show in the quota block."""
    if not balances:
        return []
    cutoff = dt.datetime.now().astimezone() - dt.timedelta(days=30)
    accounts = []
    for acct, entries in balances.items():
        daily: dict = {}
        cur_when = None
        cur_amt = None
        for e in entries:
            if not isinstance(e, dict):
                continue
            amt = e.get("amount")
            at = e.get("at")
            if not isinstance(amt, (int, float)) or isinstance(amt, bool) or not at:
                continue
            try:
                when = dt.datetime.fromisoformat(str(at).replace("Z", "+00:00"))
            except ValueError:
                continue
            if when.tzinfo is None:
                when = when.replace(tzinfo=dt.timezone.utc)
            if cur_when is None or when > cur_when:
                cur_when, cur_amt = when, amt
            if when >= cutoff:
                daily[when.astimezone().date()] = amt
        if cur_amt is None or not daily or max(daily.values()) <= 0:
            continue
        accounts.append((acct, cur_amt, [daily[d] for d in sorted(daily)]))
    accounts.sort(key=lambda a: -a[1])
    return accounts


def balance_lines(p: Paint, accounts: list, width: int) -> list:
    if not accounts:
        return []
    out = [section_header(p, "balances · 30d", width)]
    for acct, cur, vals in accounts:
        row = f"{ljust(shorten(acct, 20), 20)} {rjust(money(cur), 8)}"
        spark = sparkline(p, vals)
        if spark:
            row += " " + p.green(spark)
        out.append(shorten_styled(row, width))
    return out


def provider_lines(p: Paint, usage: dict, width: int) -> list:
    """Top providers by calls, aggregated from the gateway's model rows —
    verified: those sums equal the usage totals exactly (verify_sources.py)."""
    agg: dict = {}
    order: list = []
    for m in usage.get("models") or []:
        prov = m.get("provider") or "?"
        if prov not in agg:
            agg[prov] = {"calls": 0, "tok": 0.0, "cost": 0.0}
            order.append(prov)
        e = agg[prov]
        e["calls"] += m.get("calls") or 0
        e["tok"] += (m.get("input") or 0) + (m.get("output") or 0)
        e["cost"] += m.get("cost") or 0.0
    if not agg:
        return []
    ranked = sorted(order, key=lambda k: -agg[k]["calls"])[:5]
    max_calls = max(agg[k]["calls"] for k in order) or 1
    out = [section_header(p, "providers", width)]
    for prov in ranked:
        e = agg[prov]
        share = e["calls"] / max_calls
        chart = tone(p, share * 100, bar(share, 10))
        calls_txt = f"{e['calls']:,}c"
        row = (
            f"{ljust(shorten(prov, 12), 12)} {chart} "
            f"{rjust(calls_txt, 9)} {rjust(human(e['tok']), 9)} "
            f"{rjust('≈' + money(e['cost']), 10)}"
        )
        out.append(shorten_styled(row, width))
    return out


def headline_lines(p: Paint, usage: dict, direct_calls: int, direct_tok: float, width: int) -> list:
    tok = (usage.get("input") or 0) + (usage.get("output") or 0) + direct_tok
    calls = (usage.get("calls") or 0) + direct_calls
    errors = usage.get("errors") or 0
    cache = usage.get("cache_read") or 0
    tok_txt = human(tok) + " tok"
    cost_txt = f"≈{money(usage.get('cost') or 0)}" + (" magpie" if direct_calls else "")
    tail = [
        f"{calls:,} calls",
        cost_txt,
        f"{errors:,} err" if errors else "0 err",
    ]
    if cache:
        tail.append(f"cache read {human(cache)}")
    kept = pack(tail, width, lead=len(tok_txt) + 5)
    head = p.bold(tok_txt) + "  ·  " + " · ".join(
        p.red(part) if part.endswith("err") and errors else part for part in kept
    )
    out = [head]
    unpriced = usage.get("unpriced") or 0
    if unpriced:
        out.append(p.dim(shorten(
            f"{unpriced:,} calls have no catalog price and are excluded from cost", width)))
    return out


def tone(p: Paint, used, text: str) -> str:
    if used is None:
        return text
    if used >= 80:
        return p.red(text)
    if used >= 60:
        return p.yellow(text)
    return p.green(text)


def pack(parts: list, width: int, lead: int = 0, sep: str = " · ") -> list:
    kept: list = []
    used = lead
    for part in parts:
        add = len(part) + (len(sep) if kept else 0)
        if used + add > width:
            break
        kept.append(part)
        used += add
    return kept


def block_window_line(p: Paint, block: dict, win: dict, multi: bool, avail: int) -> str:
    name = win["window"] if multi else f"{block['title']} · {win['window']}"
    # 14 fits suffixed window names ("7 days · Fable") without truncation
    name_w = 14 if multi else 30
    used = win["used"]
    pct = "  —" if used is None else f"{used:3.0f}%"
    reset_txt = until(win["resetsAt"])
    display = win.get("display") or ""
    reserved = name_w + 1 + 1 + 4 + 1 + 7 + (0 if not display else 1 + len(display))
    bar_w = max(8, min(44, avail - reserved))
    # bar with pace tick at elapsed position
    frac = max(0.0, min(1.0, (used or 0) / 100.0))
    filled = int(round(frac * bar_w))
    cells = ["█"] * filled + ["░"] * (bar_w - filled)
    pace = win.get("_pace")
    if pace:
        tick = int(round(min(pace[0], 1.0) * bar_w))
        if 0 <= tick < bar_w:
            cells[tick] = "▸"
    chart = tone(p, used, "".join(cells))
    row = f"{ljust(shorten(name, name_w), name_w)} {chart} {pct} {rjust(reset_txt, 7)}"
    if display and visible_len(row) + 1 + len(display) <= avail:
        row += " " + p.dim(display)
    return shorten_styled(row, avail)


def block_lines(p: Paint, block: dict, width: int) -> list:
    title = block["title"]
    kind = block["kind"]
    if kind == "direct":
        out = [section_header(p, title, width)]
        # direct rows are profile/model lines; header already carries the
        # section name, rows keep the compact one-line form
        out[0] = p.bold(title) + " " + p.dim("─" * max(0, width - len(title) - 1))
        for d in block.get("direct_rows") or []:
            out.append(shorten_styled(direct_line(d, width), width))
        return out
    # header: severity-coloured title, right-aligned status segment
    worst = max((w["used"] or -1 for w in block["windows"]), default=None)
    if worst is not None and worst < 0:
        worst = None
    title_styled = p.bold(tone(p, worst, title)) if kind == "windowed" else p.bold(title)
    if block["rank"] == 0 and kind == "windowed":
        title_styled = p.bold(p.red(title))
    right_txt = ""
    pace = None
    for w in block["windows"]:
        if w.get("_pace"):
            _e, _r, empty_at = w["_pace"]
            reset = w.get("_reset_dt")
            if empty_at is not None and reset is not None and empty_at < reset:
                if pace is None or empty_at < pace[0]:
                    pace = (empty_at, w)
    if pace and block["rank"] == 0:
        right_txt = f"empty ~{pace[0].strftime('%b %d')}"
    elif block.get("balance"):
        right_txt = f"bal {block['balance']}"
    elif block["windows"]:
        nxt = min((w["_reset_dt"] for w in block["windows"] if w.get("_reset_dt")), default=None)
        if nxt:
            right_txt = f"reset in {until(nxt.isoformat())}"
    plain_len = len(title)
    row = title_styled
    if right_txt:
        gap = width - plain_len - len(right_txt) - 1
        if gap >= 1:
            row = title_styled + " " * gap + p.dim(right_txt)
    out = [shorten_styled(row, width)]
    if kind == "error":
        out.append(p.dim(shorten("no windows · " + (block.get("error") or ""), width)))
        return out
    if kind == "balance":
        out.append(p.dim("balance only · no windows"))
        return out
    if kind == "empty":
        out.append(p.dim("no windows reported"))
        return out
    multi = len(block["windows"]) > 1
    for w in block["windows"]:
        out.append(block_window_line(p, block, w, multi, width))
    today = block.get("today")
    if today:
        line = (
            f"today {today['calls']:,}c · {human(today['input'] + today['output'])} tok "
            f"· ≈{money(today['cost'])}"
        )
        if today.get("direct_calls"):
            line += f" (+{today['direct_calls']:,}c direct)"
        out.append(p.dim(shorten(line, width)))
    return out


def coming_up_strip(p: Paint, blocks: list, width: int) -> list:
    # Columns are window classes (5 hours | week | month); Credits -> month.
    _CLASS = {"5 hours": 0, "Weekly": 1, "7 days": 1, "Month": 2, "Credits": 2}

    def class_of(name):
        ci = _CLASS.get(name)
        return ci if ci is not None else _CLASS.get(name.split(" · ")[0])

    by_class: list = [[], [], []]
    for block in blocks:
        for w in block["windows"]:
            ci = class_of(w["window"])
            when = w.get("_reset_dt")
            if ci is None or when is None:
                continue
            label = block["title"]
            suffix = " · " + w["window"]
            if label.endswith(suffix):
                label = label[: -len(suffix)]
            by_class[ci].append((when, label))
    raw = []
    for name, items in zip(["5 HOURS", "WEEK", "MONTH"], by_class):
        if items:
            items.sort(key=lambda x: x[0])
            raw.append((name, items))
    if not raw:
        return []
    col_w = max(24, min(56, max(len(lbl) + 14 for _, items in raw for _, lbl in items)))
    label_w = max(8, col_w - 14)
    cols = []
    for name, items in raw:
        rows = [
            f"{shorten(lbl, label_w)} {rjust(until(when.isoformat()), 6)} {when.strftime('%b %d')}"
            for when, lbl in items
        ]
        cols.append((name, rows))
    per_row = max(1, (width + 2) // (col_w + 2))
    out = [section_header(p, "coming up — next resets", width)]
    for i in range(0, len(cols), per_row):
        chunk = cols[i:i + per_row]
        out.append(shorten_styled(
            "  ".join(p.bold(ljust(lbl, col_w)) for lbl, _ in chunk), width))
        max_e = max(len(rows) for _, rows in chunk)
        for j in range(max_e):
            out.append(shorten_styled(
                "  ".join(ljust(rows[j] if j < len(rows) else "", col_w) for _, rows in chunk),
                width))
    return out


def next_resets_lines(p: Paint, blocks: list, width: int, max_n: int) -> list:
    items = []
    for block in blocks:
        for w in block["windows"]:
            when = w.get("_reset_dt")
            if when is not None:
                items.append((when, f"{block['title']} · {w['window']}"))
    if not items:
        return []
    items.sort(key=lambda x: x[0])
    out = [section_header(p, "coming up — next resets", width)]
    for when, label in items[:max_n]:
        row = f"{when.strftime('%b %d %H:%M')} {rjust(until(when.isoformat()), 6)}  {label}"
        out.append(shorten_styled(row, width))
    return out



_ABBR = {"5 hours": "5h", "Weekly": "wk", "7 days": "7d", "Month": "mo", "Credits": "cr"}


def phone_block_lines(p: Paint, block: dict, width: int) -> list:
    """One-glance account block for narrow (phone) panes."""
    kind = block["kind"]
    title = block["title"]
    if kind == "direct":
        rows = block.get("direct_rows") or []
        calls = sum(d["calls"] for d in rows)
        tok = sum(d["input"] + d["output"] for d in rows)
        return [shorten_styled(
            f"{p.bold(title)} {calls:,}c · {human(tok)}", width)]
    # right-hand status segment (projected empty > balance > next reset)
    right = ""
    proj = None
    for w in block["windows"]:
        pace = w.get("_pace")
        reset = w.get("_reset_dt")
        if pace and pace[2] is not None and reset is not None and pace[2] < reset:
            if proj is None or pace[2] < proj:
                proj = pace[2]
    if proj is not None:
        right = f"empty {proj:%b %d}"
    elif block.get("balance"):
        right = f"bal {block['balance']}"
    elif block["windows"]:
        nxt = min((w["_reset_dt"] for w in block["windows"] if w.get("_reset_dt")), default=None)
        if nxt:
            right = until(nxt.isoformat())
    worst = max((w["used"] or -1 for w in block["windows"]), default=None)
    if worst is not None and worst < 0:
        worst = None
    title_styled = p.bold(tone(p, worst, title)) if kind == "windowed" else p.bold(title)
    if block["rank"] == 0 and kind == "windowed":
        title_styled = p.bold(p.red(title))
    title_w = width - len(right) - 1 if right else width
    if title_w < 12:
        right = ""
        title_w = width
    head = ljust(shorten(title, title_w), title_w)
    # styled title may differ in length from plain; rebuild with styled head
    head_styled = p.bold(tone(p, worst, shorten(title, title_w))) if kind == "windowed" else p.bold(shorten(title, title_w))
    if block["rank"] == 0 and kind == "windowed":
        head_styled = p.bold(p.red(shorten(title, title_w)))
    line = head_styled
    if right:
        line += " " * max(1, width - title_w - len(right)) + p.dim(right)
    out = [shorten_styled(line, width)]
    if kind == "error":
        out.append(p.dim(shorten("no windows · " + (block.get("error") or ""), width)))
        return out
    if kind in ("balance", "empty"):
        return out
    for w in block["windows"]:
        base = w["window"].split(" · ")[0]
        abbr = _ABBR.get(base, base[:3])
        pct = "  —" if w["used"] is None else f"{w['used']:3.0f}%"
        reset_txt = until(w["resetsAt"])
        display = w.get("display") or ""
        show_disp = bool(display) and width >= 54
        bar_w = max(6, min(30, width - 15 - (1 + len(display) if show_disp else 0)))
        frac = max(0.0, min(1.0, (w["used"] or 0) / 100.0))
        filled = int(round(frac * bar_w))
        cells = ["█"] * filled + ["░"] * (bar_w - filled)
        pace = w.get("_pace")
        if pace:
            tick = int(round(min(pace[0], 1.0) * bar_w))
            if 0 <= tick < bar_w:
                cells[tick] = "▸"
        chart = tone(p, w["used"], "".join(cells))
        row = f"{ljust(abbr, 3)}{chart} {rjust(pct, 4)} {rjust(reset_txt, 6)}"
        if show_disp:
            row += " " + p.dim(display)
        out.append(shorten_styled(row, width))
    return out


def render(usage, usage_alt, quotas, alpha, direct, period, width, height, p, latency, age=None,
           metric="calls", balances=None, qhist=None) -> list:
    width = max(24, width)
    height = max(10, height)
    blocks, attention = build_accounts(usage, quotas, alpha, direct)
    direct_calls, direct_tok = direct_totals(direct)

    stamp = dt.datetime.now().astimezone().strftime("%a %d %b %H:%M")
    fresh = f"{age:.0f}s old" if age is not None else f"{latency * 1000:.0f}ms"
    if width < 64:
        header = p.bold("AI USAGE") + "  " + stamp + "  " + p.dim(f"· {fresh}")
    else:
        header = p.bold("AI USAGE") + "  " + stamp + "  " + p.dim(f"· {period} · magpie · {fresh}")
    footer_src = usage.get("path", "~/.config/magpie/usage.jsonl")
    ant_note = (
        " · incl. claude oauth"
        if any(e.get("provider") == "anthropic-oauth" for e in quotas)
        else ""
    )
    if width < 64:
        footer = p.dim(
            ("magpie + hermes direct · read-only" if direct else "magpie · read-only")
            + ant_note
        )
    else:
        footer = p.dim(
            f"source {footer_src} · read-only"
            + (" · incl. hermes direct" if direct else "")
            + ant_note
        )
    body_h = height - 3  # header + rule + footer

    # KPI band (2 rows)
    kpi = headline_lines(p, usage, direct_calls, direct_tok, width)
    unpriced_extra = kpi[1:]  # unpriced note, if any
    kpi_main = kpi[:1]
    alt_txt = ""
    if usage_alt is not None:
        atok = (usage_alt.get("input") or 0) + (usage_alt.get("output") or 0)
        alt_txt = (
            f"7d {human(atok)} tok · {usage_alt.get('calls') or 0:,} calls "
            f"· ≈{money(usage_alt.get('cost') or 0)}"
        )
    worst_txt = ""
    for b in blocks:
        if b["rank"] == 0 and b["kind"] == "windowed":
            worst_txt = f"worst runway: {shorten(b['title'], 34)}"
            break
    kpi_sub = " · ".join(x for x in [alt_txt, worst_txt] if x)
    kpi_lines = list(kpi_main)
    if unpriced_extra:
        kpi_lines.extend(unpriced_extra)
    if kpi_sub:
        kpi_lines.append(p.dim(shorten(kpi_sub, width)))
    kpi_lines = kpi_lines[:3]

    att_lines = []
    for item in attention[:3]:
        att_lines.append(shorten_styled(p.red("! ") + item, width))

    buckets = usage.get("series") or []
    metric_labels = {"calls": "calls", "tokens": "tokens", "cache": "cache reads",
                     "errors": "errors", "cost": "cost"}

    def bucket_vals(m: str) -> list:
        vals = []
        for b in buckets:
            if m == "tokens":
                v = (b.get("input") or 0) + (b.get("output") or 0)
            elif m == "cache":
                v = b.get("cache_read") or 0
            elif m == "errors":
                v = b.get("errors") or 0
            elif m == "cost":
                v = b.get("cost") or 0
            else:
                v = b.get("calls") or 0
            vals.append(float(v))
        return vals

    # Every metric here reconciles against the raw usage.jsonl (verify_sources.py):
    # tokens/cache_read/cache_write match per bucket exactly; calls/errors follow
    # the gateway's non-rejected-row rule; cost is gateway-computed (internally
    # consistent — series sum equals the total).
    series = bucket_vals(metric)
    trend_series = {"calls": bucket_vals("calls"), "tokens": bucket_vals("tokens"),
                    "cost": bucket_vals("cost")}
    # Bucket granularity per period: today is hourly, 7d/30d daily, all weekly.
    chart_title = metric_labels[metric] + " / " + {"today": "hour", "7d": "day",
                               "30d": "day", "all": "week"}.get(period, "bucket")
    chart_ok = len(series) >= 2 and max(series) > 0
    # The last bucket whose window has started is the in-progress one (current
    # hour/day/week); mark it so a partial bucket isn't misread as a collapse.
    partial_value: int | None = None
    if buckets:
        now_dt = dt.datetime.now().astimezone()
        times = []
        for b in buckets:
            try:
                times.append(dt.datetime.fromisoformat(str(b.get("time") or "")))
            except ValueError:
                times.append(None)
        if all(t is not None for t in times):
            elapsed = [i for i, t in enumerate(times) if t <= now_dt]
            if elapsed:
                partial_value = elapsed[-1]
    agents_src = sorted(usage.get("agents") or [], key=lambda a: -(a.get("calls") or 0))
    max_agent_calls = max([a.get("calls") or 0 for a in agents_src], default=0)
    if any((a.get("id") == "hermes") for a in agents_src):
        max_agent_calls += direct_calls
    models_agg = unified_models(usage, direct)

    def agents_lines(w):
        if not agents_src:
            return []
        out = [section_header(p, "agents", w)]
        for a in agents_src:
            is_h = a.get("id") == "hermes"
            out.append(agent_row(p, a, w,
                                 direct_calls if is_h else 0,
                                 direct_tok if is_h else 0,
                                 max_agent_calls))
        return out

    def models_lines(w):
        if not models_agg:
            return []
        # Top 3 by calls: the full list lives in --json; the panel keeps the
        # headline models visible instead of trimming the whole section.
        top = sorted(models_agg, key=lambda m: -(m.get("calls") or 0))[:3]
        return [section_header(p, "models", w)] + [model_agg_line(m, w) for m in top]

    def all_block_lines(w, blist=None):
        out = []
        for b in (blocks if blist is None else blist):
            out.extend(block_lines(p, b, w))
        return out

    if width < 64:
        # ---- phone layout: compact accounts, next resets ----
        # (kpi band + attention are added by the common assembly below)
        body = []
        phone_h = max(4, body_h - len(kpi_lines) - len(att_lines))
        for b in blocks:
            body.extend(phone_block_lines(p, b, width))
        soon = []
        for b in blocks:
            for w in b["windows"]:
                when = w.get("_reset_dt")
                if when is not None:
                    label = b["title"]
                    suffix = " · " + w["window"]
                    if label.endswith(suffix):
                        label = label[: -len(suffix)]
                    base = w["window"].split(" · ")[0]
                    soon.append((when, label, _ABBR.get(base, base[:3])))
        soon.sort(key=lambda x: x[0])

        def soon_line(item):
            when, label, abbr = item
            return shorten_styled(
                f"{when:%b%d} {rjust(until(when.isoformat()), 6)} {abbr} {label}", width)

        if soon:
            body.append(p.dim("next resets"))
            body.extend(soon_line(x) for x in soon[:4])
        extras = []
        for m in models_agg[:3]:
            extras.append(shorten_styled(
                f"{shorten(m['name'], max(10, width - 16))} {m['calls']:,}c {human(m['tok'])}", width))
        for a in agents_src:
            is_h = a.get("id") == "hermes"
            c = (a.get("calls") or 0) + (direct_calls if is_h else 0)
            t = (a.get("input") or 0) + (a.get("output") or 0) + (direct_tok if is_h else 0)
            extras.append(shorten_styled(f"{a.get('id')} {c:,}c {human(t)}", width))
        extras.extend(soon_line(x) for x in soon[4:8])
        for e in extras:
            if len(body) >= phone_h:
                break
            body.append(e)
        body = body[:phone_h]
        while len(body) < phone_h:
            body.append("")
    elif width >= 140:
        strip = coming_up_strip(p, blocks, width)
        middle_h = max(6, body_h - len(kpi_lines) - len(att_lines) - len(strip))
        left_w = max(64, min(84, width * 42 // 100))
        right_w = width - left_w - 3

        right_blocks = [b for b in blocks if b["kind"] != "direct"]
        direct_block = next((b for b in blocks if b["kind"] == "direct"), None)
        direct_left = []
        if direct_block is not None:
            direct_left.append(section_header(p, "hermes direct", left_w))
            direct_left.extend(
                direct_line(d, left_w) for d in direct_block.get("direct_rows") or []
            )
        # Section order is priority order: providers, models (top 3), balances,
        # agents, hermes direct. Fitting is section-aware so no header is ever
        # orphaned — a section that cannot show at least one content row is
        # dropped whole and counted in the "… more lines" marker.
        bal_accounts = balance_accounts(balances or {})
        sections = [provider_lines(p, usage, left_w), models_lines(left_w),
                    balance_lines(p, bal_accounts, left_w),
                    quota_trend_lines(p, qhist or {}, left_w,
                                      skip_accounts={a for a, _, _ in bal_accounts}),
                    agents_lines(left_w), direct_left]
        avail = middle_h - sum(len(s) for s in sections)
        trend_rows = 3 if chart_ok else 0
        # Chart block overhead: leading blank + heading + axis-label line + trends.
        overhead = 3 + trend_rows
        chart_h = min(16, avail - overhead) if avail >= overhead + 3 else 0
        if chart_h == 0 and chart_ok and middle_h >= 8:
            # The trend chart is first-class: reserve a slice for it instead of
            # letting the sections below squeeze it out entirely.
            chart_h = min(8, max(5, middle_h // 4))
        room = middle_h - (chart_h + overhead) if chart_h >= 3 else middle_h
        kept: list = []
        hidden = 0
        total = sum(len(s) for s in sections)
        budget = room - 1 if total > room else room  # marker gets its own slot
        for rows in sections:
            if not rows:
                continue
            space = budget - len(kept)
            if space <= 0:
                hidden += len(rows)
                continue
            take = min(len(rows), space)
            if take == 1 and len(rows) > 1:
                hidden += len(rows)  # header with no content under it: orphan
                continue
            kept.extend(rows[:take])
            hidden += len(rows) - take
        if hidden > 0 and room >= 1:
            kept = kept[:room - 1] + [p.dim(f"… +{hidden} more lines (use --json)")]
        left_fixed = kept
        left: list = []
        if chart_h >= 3 and chart_ok:
            chart = bar_chart(p, series, left_w, chart_h, partial_value=partial_value)
            if chart:
                first_lbl = str((buckets[0] or {}).get("label") or "")
                last_lbl = str((buckets[-1] or {}).get("label") or "")
                so_far = " · so far" if partial_value == len(series) - 1 else ""
                gap = max(1, left_w - len(first_lbl) - len(last_lbl) - len(so_far))
                # The series is magpie-routed traffic only; hermes-direct (billed
                # outside magpie) is in the headline/agents rows but not here.
                scope = " · via magpie" if direct_calls else ""
                peak_val = money(max(series)) if metric == "cost" else human(max(series))
                peak_txt = f"{chart_title} · peak {peak_val}{scope}"
                left.append("")
                left.append(section_header(p, peak_txt, left_w))
                left.extend(chart)
                left.append(p.dim(f"{first_lbl}{' ' * gap}{last_lbl}{so_far}"))
                for tname in ("calls", "tokens", "cost"):
                    spark = sparkline(p, trend_series[tname])
                    if spark:
                        left.append(ljust(tname, 7) + p.green(spark))
        left.extend(left_fixed)

        right = [p.bold("quota (worst first)") + " " + p.dim("─" * max(0, right_w - 20))]
        blines = all_block_lines(right_w, right_blocks)
        right.extend(blines)
        if len(right) > middle_h:
            hidden = len(right) - middle_h
            right = right[:middle_h]
            if middle_h >= 2:
                right[middle_h - 1] = p.dim(f"… +{hidden} more lines (use --json)")

        body: list = []
        for i in range(middle_h):
            l = left[i] if i < len(left) else ""
            r = right[i] if i < len(right) else ""
            if not l and not r:
                body.append("")
            else:
                pad = " " * max(0, left_w - visible_len(l))
                body.append(f"{l}{pad} {p.dim('│')} {r}")
        body.extend(strip)
    else:
        strip = next_resets_lines(p, blocks, width, 12 if height >= 32 else 6)
        blines_all = all_block_lines(width)
        mlines = models_lines(width)
        alines = agents_lines(width)
        reserve = len(blines_all) + len(mlines) + len(alines) + len(strip)
        budget = body_h - len(kpi_lines) - len(att_lines)
        chart_h = min(8, budget - reserve - 1) if budget - reserve >= 4 else 0
        body = []
        drew_chart = False
        if chart_h >= 3 and chart_ok:
            chart = bar_chart(p, series, width, chart_h, partial_value=partial_value)
            if chart:
                scope = " · via magpie" if direct_calls else ""
                peak_val = money(max(series)) if metric == "cost" else human(max(series))
                peak_txt = f"{chart_title} · peak {peak_val}{scope}"
                body.append(section_header(p, peak_txt, width))
                body.extend(chart)
                drew_chart = True
        if not drew_chart and chart_ok:
            # Full chart doesn't fit here: keep the trend visible as one line.
            spark = sparkline(p, series)
            if spark:
                body.append(p.dim("trend ") + p.green(spark))
        body.append("quota (worst first)")
        # blocks verbatim (header line above is plain text for narrow mode;
        # styled in two-col mode via bold+rule)
        body[-1] = section_header(p, "quota (worst first)", width, upper=False)
        body.extend(blines_all)
        body.extend(mlines)
        body.extend(alines)
        body.extend(strip)
        if len(body) > budget:
            body = body[:budget]
            if budget >= 2:
                body[budget - 1] = p.dim("… more hidden (use --json)")

    out = [header, p.dim("─" * width)]
    out.extend(kpi_lines)
    out.extend(att_lines)
    out.extend(body)
    out.append(footer)
    out = out[:height]
    while len(out) < height:
        out.append("")
    return [shorten_styled(line, width) for line in out]


def render_brief(usage: dict, quotas: list, alpha: dict, direct: list, p: Paint) -> str:
    groups, _notes = quota_groups(quotas)
    direct_calls, direct_tok = direct_totals(direct)
    tok = (usage.get("input") or 0) + (usage.get("output") or 0) + direct_tok
    errors = usage.get("errors") or 0
    bits = [
        f"{human(tok)} tok",
        f"{(usage.get('calls') or 0) + direct_calls:,} calls",
        f"≈{money(usage.get('cost') or 0)}",
    ]
    if errors:
        bits.append(p.red(f"{errors} err"))
    if groups:
        worst = groups[0]
        used = worst["worst"]
        name = shorten(worst["label"], 22)
        bits.append(tone(p, used, f"worst {name} {'—' if used is None else f'{used:.0f}%'}"))
    return p.bold("AI") + "  " + " · ".join(bits)


def visible_len(line: str) -> int:
    count = 0
    i = 0
    while i < len(line):
        if line[i] == "\033":
            j = line.find("m", i)
            i = len(line) if j < 0 else j + 1
            continue
        count += 1
        i += 1
    return count


def paint_frame(lines: list, width: int, height: int = None) -> str:
    h = height if height is not None else len(lines)
    padded = []
    for i in range(h):
        line = lines[i] if i < len(lines) else ""
        line = shorten_styled(line, width)
        padded.append(line + " " * max(0, width - visible_len(line)))
    return "\033[H" + "\n".join(padded) + "\033[0J"


def now_stamp() -> str:
    return dt.datetime.now().astimezone().strftime("%a %d %b %H:%M")


def main(argv: list) -> int:
    ap = argparse.ArgumentParser(prog="aiusage", description="AI usage + quota board (magpie-backed, read-only)")
    ap.add_argument("--watch", "-w", action="store_true", help="repaint in place until Ctrl-C")
    ap.add_argument("--interval", type=float, default=15.0, help="seconds between repaints in --watch (default 15)")
    ap.add_argument("--usage-interval", type=float, default=60.0, help="seconds between usage refetches in --watch (default 60)")
    ap.add_argument("--period", default="today", choices=("today", "7d", "30d", "all"), help="usage window (default today)")
    ap.add_argument("--metric", default="calls", choices=("calls", "tokens", "cache", "errors", "cost"),
                    help="chart series (default calls); all metrics reconcile against usage.jsonl via verify_sources.py")
    ap.add_argument("--json", action="store_true", help="print merged raw JSON and exit")
    ap.add_argument("--brief", action="store_true", help="print one status line and exit")
    ap.add_argument("--width", type=int, default=0, help="panel width (default: terminal width)")
    ap.add_argument("--no-color", action="store_true", help="disable ANSI colour")
    args = ap.parse_args(argv)

    color = not args.no_color and sys.stdout.isatty()
    p = Paint(color)

    # alpha (CommandCode monthly resets) in background
    threading.Thread(target=alpha_loop, daemon=True).start()

    def term_w_h():
        tw, th = shutil.get_terminal_size((100, 40)).columns, shutil.get_terminal_size((100, 40)).lines
        return (args.width or tw), th

    if args.json:
        try:
            usage = fetch_usage(args.period)
            quotas = fetch_quotas(refresh=True)
        except GatewayError as exc:
            print(f"aiusage: {exc}", file=sys.stderr)
            return 1
        ant = fetch_anthropic_entry()
        if ant:
            quotas.append(ant)
        # give the alpha thread a brief chance, then patch Credits resets
        deadline = time.time() + 8
        while time.time() < deadline and not alpha_snapshot():
            time.sleep(0.2)
        alpha = alpha_snapshot()
        for entry in quotas:
            info = alpha_for_entry(entry, alpha)
            if info:
                for w in entry.get("windows") or []:
                    if w.get("name") == "Credits":
                        w["resetsAt"] = info["period_end"].isoformat()
        groups, notes = quota_groups(quotas)
        print(json.dumps({"usage": usage, "quotas": quotas, "groups": groups, "notes": notes}, indent=1))
        return 0

    if not args.watch:
        t0 = time.time()
        try:
            usage = fetch_usage(args.period)
            quotas = fetch_quotas(refresh=False)
        except GatewayError as exc:
            print(f"aiusage: {exc}", file=sys.stderr)
            return 1
        ant = fetch_anthropic_entry()
        if ant:
            quotas.append(ant)
        direct = fetch_hermes_direct()
        balances = fetch_balances()
        qhist = fetch_quota_history()
        if args.brief:
            print(render_brief(usage, quotas, alpha_snapshot(), direct, p))
            return 0
        width, term_h = term_w_h()
        usage_alt = None
        if args.period == "today":
            try:
                usage_alt = fetch_usage("7d")
            except GatewayError:
                usage_alt = None
        fetched_at = time.time()
        deadline = time.time() + 6
        while time.time() < deadline and not alpha_snapshot():
            time.sleep(0.2)
        alpha = alpha_snapshot()
        height = term_h if sys.stdout.isatty() else 40
        lines = render(usage, usage_alt, quotas, alpha, direct, args.period,
                       width, height, p, fetched_at - t0, metric=args.metric,
                       balances=balances, qhist=qhist)
        end = len(lines)
        while end > 0 and visible_len(lines[end - 1]) == 0:
            end -= 1
        for line in lines[:end]:
            print(shorten_styled(line, width))
        return 0

    # ---- watch ----
    usage = None
    quotas: list = []
    direct: list = []
    balances: dict = {}
    qhist: dict = {}
    usage_alt = None
    last_usage = 0.0
    last_quota = 0.0
    last_title = 0.0
    tty = sys.stdout.isatty()
    stop = {"flag": False}

    def _stop(signum, frame):  # noqa: ARG001
        stop["flag"] = True

    for sig in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGHUP", None)):
        if sig is None:
            continue
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):
            pass

    if tty:
        sys.stdout.write("\033[?1049h\033[?25l")
        sys.stdout.flush()
    try:
        while not stop["flag"]:
            tick = time.time()
            width, term_h = term_w_h()
            t0 = time.time()
            try:
                if usage is None or (tick - last_usage) >= args.usage_interval:
                    usage = fetch_usage(args.period)
                    if args.period == "today":
                        try:
                            usage_alt = fetch_usage("7d")
                        except GatewayError:
                            pass
                    direct = fetch_hermes_direct()
                    balances = fetch_balances()
                    qhist = fetch_quota_history()
                    last_usage = time.time()
                if (tick - last_quota) >= QUOTA_REFRESH_AFTER:
                    quotas = fetch_quotas(refresh=True)
                    ant = fetch_anthropic_entry()
                    if ant:
                        quotas.append(ant)
                    last_quota = time.time()
                alpha = alpha_snapshot()
                age = max(0.0, tick - last_usage) if last_usage else None
                lines = render(usage, usage_alt, quotas, alpha, direct, args.period,
                               width, term_h, p, time.time() - t0, age=age,
                               metric=args.metric, balances=balances, qhist=qhist)
            except GatewayError as exc:
                lines = [p.red("aiusage: gateway unreachable"), p.dim(str(exc)), p.dim(now_stamp())]
                lines += [""] * max(0, term_h - len(lines))
            # pane title (plain brief, merged totals) on the data cadence
            if tty and usage is not None and (tick - last_title) >= 15:
                try:
                    plain = Paint(False)
                    brief = render_brief(usage, quotas, alpha_snapshot(), direct, plain)
                    sys.stdout.write(f"\033]2;{brief}\007")
                    last_title = tick
                except Exception:
                    pass
            try:
                if tty:
                    sys.stdout.write(paint_frame(lines, width, term_h))
                else:
                    print("\n".join(lines))
                sys.stdout.flush()
            except OSError:
                break
            deadline = time.time() + 1.0
            while not stop["flag"] and time.time() < deadline:
                time.sleep(min(0.2, max(0.0, deadline - time.time())))
    finally:
        if tty:
            try:
                sys.stdout.write("\033[?25h\033[?1049l")
                sys.stdout.flush()
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
