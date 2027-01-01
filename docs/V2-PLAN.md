# KAIUSAGE v2 — Audited and Executed Plan

> **Status:** Implemented in this tree and released as **v1.0.3** (the v2
> plan line: history/forecasts/auto-refresh plus the machine-agnostic local
> tracker with host-prefixed account identities). Baseline was v1.0.2 at
> `c78eab6`. This document records the audited decisions and the exact
> implementation so reviewers can audit what shipped, not just what was
> proposed.

## 1. Audit corrections applied before implementation

The draft plan was audited against the tree; these issues were fixed in the
plan and the code:

- **Already-decoded fields:** `Window.remaining`, `Quota.readAt` and
  `Quota.lastServedAt` already existed in `app/src/data.blood`. Phase 0 no
  longer re-adds them. Only genuinely dropped fields are recovered:
  `Window.holds`, series timing fields, etc.
- **Shared tab/period constant:** `TABS` was used for both view count and
  period cycling. v2 uses separate `TAB_COUNT = 5` and `PERIOD_COUNT = 4`
  (`app/src/model.blood`), so adding History cannot corrupt `P`/`Shift-P`.
- **IPC contract made explicit:** the helper `serve()` now parses stdin
  commands (`history` vs refresh/legacy) and the TUI parser
  (`app/src/main.blood:consume_frames`) dispatches `{"kind":"history"}`
  frames before live/error decoding. No frame can silently refetch.
- **Fixture/offline rule:** fixture/offline modes never write history and
  tests use temporary `KAIUSAGE_HISTORY_DIR` overrides, not fixture writes.
- **Forecast/alert contradiction removed:** current `used` drives severity
  and alerts as before; forecasts are explicitly labelled estimates and
  never sort quotas or trigger alerts. Alerts fire only on actual ≥80% /
  100% crossings, announced once per `(group, window, resetsAt)`.
- **Schema matched to the real contract:** archive quotas from raw
  `quotas[].windows[]` (provider/name/user/window/used/remaining/`holds.since`),
  not from `groups[].windows[]`, which lack `remaining`/`holds`.
- **Privacy disclosed:** local history stores account/window labels from the
  source rollups (which may include account identifiers) and is opt-in,
  mode `0600`/dir `0700`. In `local` mode the reader *is* the tracker host;
  enabling history there writes under that user's home, so the plan states
  that explicitly instead of claiming no tracker-host writes ever.
- **Consistency under concurrency:** append/compaction uses an exclusive
  `flock` lock file; compaction is atomic temp-file + rename, with periodic
  pruning (hourly/size trigger) and read-time dedup. Multiple dashboards
  cannot interleave a rewrite.
- **Cross-granularity merge resolved:** only `bucket == "day"` buckets
  (7d/30d rollups) are merged into daily history. Hourly and weekly buckets
  are not blended into that series; missing dates are explicit gap points.
- **Cold start documented:** history defaults off (D2). If enabled, a first
  live capture backfills the daily buckets present in the 30d rollup.
- **Deliverables included:** version bumped to 1.0.3, installer default tag
  updated, history remains inside the existing single helper file so
  `install.sh` copying `scripts/live_snapshot.py` is sufficient, docs/help/
  tests/config example updated.
- **Forecast rule bug fixed:** the draft's “elapsed < time until reset”
  condition was wrong; v2 requires `since < now < reset`, with `reset > since`.
- **Growth math corrected:** bundled `data/*.json` is 100,310 bytes, not
  108 KB; full-payload hourly retention would still be ~207 MiB, which is why
  the compact per-capture projection is archived.
- **Phase 0 scope trimmed:** only fields used by history/forecasts or the
  archive schema are decoded; unused session/provider-key payloads are not.

## 2. Executed phases

### Phase 0 — Recover useful fields

`app/src/data.blood` now decodes:

- `Holds { since, tokens, cost, priced, used }` and `Window.holds`.
- `SeriesPoint`: `retried`, `timed`, `ttft_ms`, `decode_ms`, `decode_out`,
  `decode_n`.
- History frame structs: `HistoryPoint { label, time, present, calls, errors,
  input, output, cost, retried, timed }`, `HistoryPayload { kind, enabled,
  source_label, captures, days, retention_days, first_captured_at,
  last_captured_at, series, skipped_lines, note }`.

`decode_snapshot` still degrades malformed input to an empty snapshot;
`decode_history` accepts only `kind == "history"`.

### Phase 1 — Local history archive (helper-owned)

Implemented in `scripts/live_snapshot.py`; no second script to install:

- Config/env keys: `KAIUSAGE_HISTORY_ENABLED` (default `0`), optional
  `KAIUSAGE_HISTORY_DIR`, `KAIUSAGE_HISTORY_RETENTION_DAYS` (default `90`,
  range 1–3650), validated in `load_profile`.
- Default location:
  `$XDG_DATA_HOME/kaiusage/history/<sanitized-label>/history.jsonl` (fallback
  `~/.local/share/kaiusage/history/<label>/`). `KAIUSAGE_HISTORY_DIR`
  overrides the directory exactly.
- Only `ssh`/`local` modes with history enabled archive captures; `fixture`
  and `offline` never write.
- One JSONL record per capture, schema version 1:
  - `captured_at`, `source_label`
  - `periods` keyed `today|week|month|all`, each with `period`, `since`,
    `bucket`, compact `series` (time/label + metric fields) and `totals`
  - `quotas` from raw quota windows (provider/name/user/plan/kind/window,
    used/remaining/resetsAt/display/`holds_since`)
- No `sessions`, `providerKeys`, `callerKeys`, or profile/SSH data archived.
- `0600` file, `0700` directory, `.lock` with exclusive `flock`, atomic
  compaction via temp file + `os.replace`; retention and corrupt lines are
  pruned/ignored safely.
- Best-effort: archive failure never blocks a live frame.
- CLI: `kaiusage --history` / `kaiusage history`, and
  `kaiusage --history-clear [--force]` / `kaiusage history clear [--force]`
  delegate to the helper. `--history` is read-only; `--history-clear` removes
  only the local archive files.
- `doctor` reports history status and directory without writing.

### Phase 2 — History tab + honest forecasts

- New `app/src/history.blood`, tab 5 (`5 HISTORY`), loaded lazily through the
  existing helper stdin/stdout pipe (`history\n` command → framed
  `{"kind":"history",...}` payload). Startup never waits for history.
- `Dashboard` tracks `history`, `history_loaded`, `history_loading`,
  `history_stale`; live refreshes mark history stale so an open History tab
  reloads after the next live frame without duplicate requests.
- History view shows CAPTURES / DAYS COVERED / FIRST / LAST cards and a
  daily usage chart. Missing dates are emitted by the helper as
  `present: false` points and rendered as `·` with a `· = missing day (gap)`
  note; no interpolation. Skipped corrupt lines are surfaced.
- Disabled/no-history/offline/headless states have explicit copy.
- Forecasts (`model.blood:forecast_used`):
  - Requires `0 < used < 100`, a parseable future `resetsAt`, and a start:
    `holds.since` or nominal span `5 hours` / `7 days` / `Weekly`.
  - `Month*` and `Credits*` windows are never forecast.
  - Requires `reset > since`, `elapsed = now - since > 0`,
    `left = reset - now > 0`.
  - `projected = min(100, used + (used / elapsed) * left)`, displayed in
    quota card metadata as `projected 92% at reset (pace)`; ineligible
    windows show `projected —`.

### Phase 3 — Auto-refresh + in-TUI alerts

- `KAIUSAGE_AUTO_REFRESH_SECS` (default `0`, clamped 0–3600) is read at
  dashboard init. When live and non-zero, `LiveApp` sends one `refresh\n`
  request per interval; manual `R` still works; no concurrent requests.
  Tick-based cadence uses the 250 ms live tick (4 ticks/sec).
- Alerts: on `Dashboard.apply_live`, windows at ≥80%/100% produce a status
  message (`Alert: ... exhausted` / `Alert: ... at N%`) once per
  `(group, window, resetsAt)` key, tracked in `alert_seen`; the existing
  attention rail remains the severity surface. No desktop/webhook alerts.

## 3. Non-negotiables retained

- Tracker stays read-only; no tracker-side change in any phase.
- `unpriced` excluded from spend; empty states explicit; forecasts are
  labelled pace estimates; UTC timestamps retained.
- One derivation point (`model.blood`; `history.blood` draws only).
- Headless rendering remains deterministic from the bundled snapshot.
- `R`, `P`, `1-5`, `--doctor`, and the `@@KAI_BEGIN@@`/`@@KAI_END@@`
  protocol remain; v1 live/refresh lines keep working.

## 4. Test status

Run against this tree with pinned Blood 0.0.19:

- `blood check`: ok
- `blood test`: **53 passed, 0 failed** (including holds/series decode,
  forecast eligibility/pace, history decode/render/gap, alert dedup, 5-tab
  period isolation, 5-view responsive matrix)
- `tests/cli_test.py`: **207 checks pass** (5-view frames, History headless
  state, 1-5 keys, period wrap while on History, `--history` command,
  responsive sizes)
- `tests/test_connection.py`: 13 tests pass (profile/doctor/install)
- `tests/test_history.py`: 10 tests pass (private append, dedup, gaps/corrupt
  lines, retention, fixture/offline no-write, clear, framed protocol, local
  archive, PTY live History + auto-refresh)
- `tests/interactive_test.py --offline`: **24 checks pass** (Tab cycle
  includes History, then wraps Overview)
- `tests/interactive_test.py` (live): **23 checks pass** (local tracker)
- `tests/test_local_aiusage.py`: **10 tests pass** (temp SQLite fixtures;
  host-prefixed accounts for every discovered provider, gateway mode, Codex +
  Anthropic + agy quota mapping, standard-path auto-discovery, bundled fallback)

## 5. Compiler audit (newest update)

- Installed default was Blood 0.0.29; newest upstream is **0.0.30**
  (published 2027-01-01), a focused point release with
  `api-diff: 0 removed, 0 changed, 0 added`.
- Tested directly: 0.0.19 and 0.0.23 pass `blood check`; 0.0.29 and 0.0.30
  fail identically in `vendor/batatui/src/main.blood:149` (`std.sys.Host`
  `service_wiring` in `batatui.main`). 0.0.30 adds nothing relevant to v2
  (only ownership/staged-build/Clang/pkg fixes). Compiler upgrade is a
  separate vendored-Batatui/workspace prerequisite, not part of v2.

## 5b. Addendum: machine-agnostic local tracker (release 1.0.3)

Machines can hold different provider logins. `scripts/local_aiusage.py`
implements the same `aiusage --json --period` contract from whatever exists
on the current machine, with no machine-specific hardcoding:

- **Local magpie gateway first:** if `MAGPIE_GATEWAY` (default
  `http://127.0.0.1:3425`) is reachable, use its usage + quotas as the
  primary source (covers every provider the gateway routes; verified against
  a local gateway: codex, commandcode, opencode-go, ollama-cloud,
  opencode-zen-free, plus local Anthropic/Codex additions).
- **Otherwise auto-discover local state:** OpenCode `opencode.db` under XDG /
  `~/.local/share/opencode` (per assistant call: tokens, cost, timing, errors),
  Hermes `state.db` / `auth.json` under `$HERMES_HOME` / `~/.hermes`
  (`session_model_usage` aggregates bucketed by `last_seen`), Claude
  credentials/account, and Codex `auth.json`.
- **Local quotas:** Anthropic OAuth, Codex ChatGPT usage, and `agy` Gemini
  Models limits (`agy usage --json`, remaining fractions converted to used %,
  weekly -> `7 days`, 5h -> `5 hours`) are fetched with per-host 5-minute
  caches and locks; gateway-reported provider families win when present.
  Provider aliases are canonicalized and unknown providers get generic
  `<host>/opencode/<provider>` or `<host>/hermes/<provider>` labels.
- **Differentiation:** every locally discovered account/quota user is
  host-prefixed `<hostname>/<provider>/<identity>` (Claude email, Codex account
  id, credential label), so different logins on the same provider never merge.
  Override the host label with `AIUSAGE_LOCAL_HOST`; `fixture`/`offline` never
  write anything.
- **Production wiring:** `local` mode falls back to the bundled tracker when
  `KAIUSAGE_LOCAL_BIN` is unset; `install.sh --mode local` writes that path by
  default; `local_aiusage.py` is copied by `install.sh` and `make dist`.
  With no existing profile/connection flags in a terminal, `install.sh` runs
  a `/dev/tty` first-run wizard (local/SSH/offline, label, history, optional
  hc/herdr pane), writes the profile, and runs `doctor` automatically
  (`--no-doctor` skips; `hc` named-terminal pane via `ensure_hc_pane.py`).
  Tests: `tests/test_local_aiusage.py` (10 tests: temp SQLite fixtures,
  host-agnostic labels for every discovered provider, gateway mode, Codex +
  Anthropic + agy quota mapping, standard-path discovery, bundled fallback).

## 6. Rollback

- Disable both `KAIUSAGE_HISTORY_ENABLED` and `KAIUSAGE_AUTO_REFRESH_SECS`
  to recover v1.0.2 behavior except inert Phase 0 decoding.
- `kaiusage --history-clear --force` removes the local archive only.
- No tracker-side change exists to roll back.
