# KAIUSAGE — AI usage dashboard (Blood + Batatui)

A frontier-grade terminal dashboard for any host running an `aiusage`-compatible tracker (the `--json` rollup command used here), built with [Batatui](https://github.com/orhun/batatui) and [Blood](https://github.com/anomalyco/blood). Point it at your own tracker — over SSH, locally, or offline — in about a minute (see [docs/CONNECTING.md](docs/CONNECTING.md)).

It turns the tracker's `--json` rollups into an interactive, responsive five-view command center: spend and token pulse charts, sortable model routes with a selected-route dossier, worst-first subscription quotas with reset runways and paced forecasts, agent/account economics, and an opt-in local history view. The binary ships with a bundled snapshot and can refresh all four periods live from your tracker host over one SSH connection with `R` (or an optional auto-refresh interval).

![KAIUSAGE Overview](docs/screenshots/overview.png)

## Try it

```sh
# one line (Ebbwater mirror: installer + tarball hosted on ebbwater.net):
# In a terminal this runs a first-time wizard: local tracker / remote SSH /
# offline, history + optional hc pane, writes the profile, then runs doctor.
curl -fsSL https://www.ebbwater.net/tools/kaiusage/install.sh | sh

# non-interactive remote install:
curl -fsSL https://www.ebbwater.net/tools/kaiusage/install.sh | sh -s -- --host user@tracker-host --label my-tracker

# ...or from a checkout / release tarball:
./install.sh                      # wizard when no profile exists
./install.sh --host user@tracker-host --label my-tracker   # flag-driven setup
kaiusage doctor                                            # validate + one live fetch
kaiusage                                                   # dashboard (also: ./kaiusage from the repo)

./kaiusage --offline        # bundled snapshot only, no helper
./kaiusage --help

# optional persistent pane:
./install.sh --mode local --herdr-pin   # uses `hc` when available
hc attach kaiusage                       # detach with Ctrl+\
```

The installed command works from any directory. Running `./kaiusage` inside a
checkout also works and reads the same profile. Full connection guide —
ordinary SSH, restricted keys, local/fixture modes, and the Herdr pin —
lives in **[docs/CONNECTING.md](docs/CONNECTING.md)**.

The bundled snapshot in `data/` was captured from a tracker host at **2026-12-25T08:07:58Z** (`aiusage --json` for `today`, `7d`, `30d`, `all`; account labels anonymized). At that moment the tracker's local day had just rolled over, so the bundled `today` rollup is honestly empty; `30d` is the opening view and the live refresh pulls the current numbers. If you are reading this later, press `R` or run `make refresh` (it fetches fresh data and rebuilds the binary).

## What is in it

| View | What it answers |
| --- | --- |
| **1 Overview** | Spend, tokens, calls, error rate and cache leverage with sparklines; an attention rail; a 30-period usage pulse you can switch between calls / tokens / spend / errors; the worst window of every subscription account with a reset runway; top routes by spend and agent load. |
| **2 Models** | Provider mix (spend share + route count), a ranked table of every model/account route sortable by spend, calls, tokens or errors, and a dossier for the selected route: unit cost, token anatomy, period share and share meters. |
| **3 Quotas** | Every subscription window sorted worst-first, with used meters, percentage, reset countdown and exact UTC reset instant; auth errors, empty plans and credit balances get their own cards; a masonry layout plus an upcoming-resets strip when space allows. |
| **4 Agents** | Derived unit economics (tokens/call, spend/call, cache hit rate, retry rate, error rate, unpriced calls), a selectable agent leaderboard with fleet share, an account ledger, token anatomy and error forensics. |
| **5 History** | Opt-in local archive (off by default): captures, covered days, and archived daily usage from 7d/30d rollups. Missing days render as explicit gap marks (`·`); headless/offline shows an explanatory empty state. |

### Screens

| Models | Quotas |
| --- | --- |
| ![Models view](docs/screenshots/models.png) | ![Quotas view](docs/screenshots/quotas.png) |
| **Agents** | **Help overlay** |
| ![Agents view](docs/screenshots/agents.png) | ![Help overlay](docs/screenshots/help.png) |

Compact layouts are designed, not squeezed: the overview collapses to four KPI cards, the pulse gets its own full-width card and the quota runway becomes a compact summary at **100×30**:

![Compact overview at 100x30](docs/screenshots/compact.png)

The quotas view at 100×30 switches to compact account cards with two columns, and still keeps the attention rail:

![Compact quotas at 100x30](docs/screenshots/quotas-compact.png)

Supported from **160×44** down to **60×20** (recommended 120×36+). Every view was rendered and checked at 160×44, 120×36, 100×30, 80×24 and 60×20 in the test suite.

## Keys

| Key | Action |
| --- | --- |
| `1` `2` `3` `4` `5` | Jump to Overview / Models / Quotas / Agents / History |
| `Tab` / `Shift-Tab`, `←` / `→` | Next / previous view |
| `P` / `Shift-P` | Cycle period: Today → 7D → 30D → All (and back) |
| `C` | Overview: cycle chart metric Calls → Tokens → Spend → Errors |
| `S` | Models: cycle sort Spend → Calls → Tokens → Errors |
| `J` / `K` or `↓` / `↑` | Move selection (Models routes, Agents, Quotas scroll) |
| `G` / `g` | Last / first row |
| `R` | Refresh all four rollups live from your tracker host |
| `?` | Toggle help; `J`/`K` scroll it, `Esc` closes it |
| `Q` / `Esc` / `Ctrl-C` | Quit (Esc closes the help dialog first) |

While a live refresh is in flight the header shows an animated `SYNC` badge; it becomes `● LIVE` on success, or falls back to `● SNAPSHOT` with a readable error in the status bar if SSH or the helper fails. The last good data is never discarded. Quota cards show a linear-pace forecast (`projected 92% at reset (pace)`) when a `holds.since` or nominal 5h/7d span is known; otherwise `projected —`. New ≥80%/100% crossings are announced once in the status/attention rail (no external notifications). `KAIUSAGE_AUTO_REFRESH_SECS` optionally requests a refresh at that interval; `0` keeps manual `R`.

## Headless rendering

Every view renders deterministically without a TTY, which is what the tests and screenshots use:

```sh
./kaiusage --plain --width 160 --height 44
./kaiusage --plain --period 7d --tab models --sort calls
./kaiusage --plain --width 100 --height 30 --tab quotas
./kaiusage --plain --keys "2,s,down,down"
./kaiusage --cells --width 160 --height 44 --tab agents > frame.tsv
python3 tools/render_png.py out.png --cols 160 --rows 44 frame.tsv
```

| Flag | Meaning |
| --- | --- |
| `--plain` / `--cells` | One frame as text or as TSV cells (`symbol`, `fg`, `bg`, `modifier bits`, `underline`). |
| `--width W` `--height H` | Frame size for headless modes (default 160×44). |
| `--period today\|7d\|30d\|all` | Opening period (default `30d`). |
| `--tab overview\|models\|quotas\|agents\|history` | Opening view. |
| `--metric calls\|tokens\|cost\|errors` | Opening pulse metric. |
| `--sort cost\|calls\|tokens\|errors` | Model table sort. |
| `--select N` | Preselect row N on Models and Agents. |
| `--keys a,b,c` | Scripted keys: `tab`, `backtab`, `up`, `down`, `left`, `right`, `enter`, `esc`, `space`, or literal characters. `R` only works interactively. |
| `--offline` | Interactive launch without the live helper. |
| `--doctor` / `doctor` | Validate the connection profile and fetch once (`--doctor-json` for machine-readable output). |
| `--history` / `--history-clear [--force]` | Inspect or delete the local opt-in history archive. |

Connection settings live in a profile file (`~/.config/kaiusage/kaiusage.env`,
override with `KAIUSAGE_CONFIG`): `KAIUSAGE_MODE=ssh|local|fixture|offline`,
`KAIUSAGE_SSH_TARGET`, `KAIUSAGE_SOURCE_LABEL`, `KAIUSAGE_REMOTE_BIN`,
`KAIUSAGE_REMOTE_COMMAND` (restricted-key forced command), `KAIUSAGE_LOCAL_BIN`,
`KAIUSAGE_HISTORY_ENABLED` (default `0`), `KAIUSAGE_HISTORY_DIR`,
`KAIUSAGE_HISTORY_RETENTION_DAYS=90`, `KAIUSAGE_AUTO_REFRESH_SECS=0`.
Environment variables and CLI flags override the file. In `local` mode the
bundled `scripts/local_aiusage.py` is used when `KAIUSAGE_LOCAL_BIN` is unset;
it auto-discovers a local magpie gateway or local agent state and host-prefixes
accounts. History records are local (`0600`, under
`$XDG_DATA_HOME/kaiusage/history/<label>/` by default), never bundled, and never
written by `fixture`/`offline` modes. See [docs/CONNECTING.md](docs/CONNECTING.md).

## How the data gets here

```text
tracker host                                this repo / your terminal
─────────────────────────────────────────     ──────────────────────────────────────────────
~/.local/bin/aiusage --json --period P        scripts/live_snapshot.py --serve
  ├── today (hourly)                            ├── one SSH connection
  ├── 7d    (daily)                             ├── four aiusage reads in parallel
  ├── 30d   (daily)                             ├── payload framed by @@KAI_BEGIN@@/@@KAI_END@@
  └── all   (weekly)                            └── merges {captured_at, source_host, periods}
        │                                                   │
        ▼                                                   ▼
data/{today,week,month,all}.json  ──► tools/gen_snapshot.py ──► app/src/snapshot.blood
  (bundled baseline, embedded in the binary)                  (standalone startup data)
                                                            │
                                                            ▼
                                              bin/kaiusage (Blood + Batatui)
                                                ├── interactive: LiveApp spawns helper, reads frames incrementally
                                                └── headless: TestBackend renders a frame and prints plain/cells
```

- **Source of truth:** your existing `aiusage` tracker host. KAIUSAGE does not read secrets or talk to the gateway directly; it calls the same read-only `--json` command the tracker uses.
- **Live protocol:** the helper stays alive on stdin/stdout. It emits a framed payload immediately, then refetches whenever the TUI writes `refresh\n`. A fetch failure is emitted as an error frame, so the TUI shows the exact error and returns to its previous badge state instead of spinning.
- **Fetch speed:** the four period reads run concurrently inside one SSH invocation. A measured first frame after the parallelization took **1.67 s** (previously 6–15 s sequential). A slow or missing tracker host never blocks startup: the bundled snapshot paints immediately and the live frame replaces it when it arrives.
- **Freshness:** the header badge separates `● SNAPSHOT` (bundled), `● LIVE` (helper frame applied), and `● OFFLINE`/error states. Footer shows the capture time in UTC.
- **Midnight edge case:** stamps are displayed in UTC regardless of the tracker host's timezone; when the tracker's local day rolls over, `today` can legitimately be zero. The UI renders explicit zero states (“No activity recorded in this series.”) rather than disappearing panels.

## Architecture

This is a Blood package that depends on a vendored copy of Batatui at commit `148b86c` (MIT, `vendor/batatui/`), pinned through the workspace manifest:

```text
workspace.blood
app/
  package.blood            Blood package + Batatui path dependency + ffi grant
  src/
    main.blood             CLI, headless renderer, LiveApp/OfflineApp, framed protocol parser
    pages.blood            screen shell: header, page, modal, footer
    chrome.blood           top bar, live badge, contextual footer hints, help modal
    overview.blood         attention rail, KPI cards, hand-drawn pulse chart, runway, leaders
    models.blood           provider mix, route table + scrolling, route dossier
    quotas.blood           severity cards, masonry layout, compact cards, upcoming resets, forecasts
    agents.blood           derived efficiency, agent leaderboard, account ledger, forensics
    history.blood          opt-in local archived daily usage view with explicit gap marks
    model.blood            Dashboard state, keys, rankings, quota-card/forecast/alert derivation
    data.blood             std.Json structs for aiusage output, live payload and history frame
    fmt.blood              formatting, clipping, RFC 3339 parsing/countdowns, money/human units
    theme.blood            KAIUSAGE palette, severity/heat/provider/agent colors
    ui.blood               panels, KPI cards, chips, meters, rails, hints, modal primitives
    snapshot.blood         generated: four embedded snapshot JSON strings
    tests.blood            53 Blood tests (data, math, keys, rankings, forecasts, history, render matrix)
data/                      today.json, week.json, month.json, all.json, meta.json
docs/screenshots/          README renders generated from the real binary
docs/V2-PLAN.md            audited + executed v2 plan (history, forecasts, auto-refresh)
reference/                 original aiusage tracker README + source (data contract lineage)
scripts/live_snapshot.py   fetch helper: ssh/local/fixture/offline, --serve, --doctor, history archive/CLI
scripts/local_aiusage.py   machine-agnostic local tracker: local magpie gateway or OpenCode/Hermes/Claude/Codex state, host-prefixed accounts
scripts/kaiusage-source    restricted source-host wrapper (SSH forced command)
scripts/install-source-host.sh  installs the wrapper + optional authorized_keys line
install.sh                 client installer: prefix copy, command link, profile writer
config/kaiusage.env.example  annotated connection-profile template
integrations/herdr/        persistent Herdr/hc pane: ensure_hc_pane.py (herdr-core `hc`), legacy ensure_pane.py + plugin manifest, run-kaiusage.sh restart loop
docs/CONNECTING.md         standard connect guide: profiles, SSH alias, restricted keys, history, Herdr
tools/                     gen_snapshot.py, refresh_snapshot.py, screenshots.py, render_png.py
tests/                     cli_test.py, test_connection.py, test_history.py, test_local_aiusage.py, interactive_test.py (PTY + pyte)
vendor/batatui/            Batatui source, license and package manifest
kaiusage                   POSIX launcher → bin/kaiusage
bin/kaiusage               compiled release binary (~1.1 MB)
```

Design decisions worth knowing:

- **No runtime dependencies beyond `python3` and `ssh`** for live refresh. Headless rendering, `--offline`, and the bundled snapshot need neither.
- **One source of truth per derived number.** `model.blood` owns all aggregates, forecasts and alerts; the five screen modules only draw.
- **Hand-drawn pulse chart.** Bars use eighth-block glyphs, a centred layout that adapts to 7 / 11 / 24 / 30 buckets, quiet dotted grid lines, a bright in-progress bucket, and an automatic fallback from chunky 2-column bars to 1-column bars for 30-day views.
- **Severity is consistent.** Mints and teal mean healthy, amber 60–79%, orange 80–94%, rose ≥95% (critical) and `EXHAUSTED` at 100%. The same scale drives bars, card titles, attention rails and upcoming resets.
- **Information density with air.** The 160×44 overview intentionally keeps five KPI cards at 5 rows rather than 6: title chip, value, context, sparkline, border. Panels use gaps and hairline borders rather than heavy nested boxes.
- **Truthful empty and error states.** Zero periods, missing attribution, unpriced calls, auth failures, missing reset stamps, and rollups with no future resets all have dedicated copy and layouts.

## Build, test, refresh

Prerequisites to rebuild: Blood **0.0.19** (pinned; see Known boundaries) at `~/.blood/bin/blood`, Clang/LLD 16+, GNU Make, Python 3, and `pyte` + Pillow for the optional PNG/interactive tests.

```sh
make build        # blood build --release → bin/kaiusage
make test         # 53 native Blood tests
make verify       # check + test + build + CLI/connection/history tests + PTY tests (offline and live)
make refresh      # fetch fresh four-period snapshot from your tracker host, regenerate snapshot.blood, rebuild
make screenshots  # regenerate docs/screenshots from the built binary
make live-check   # fixture parse + one live fetch sanity check
make install      # ./install.sh into ~/.local/kaiusage + ~/.local/bin/kaiusage
make doctor       # kaiusage doctor (profile validation + one fetch)
make herdr-pin    # pin a Herdr/hc pane (uses `hc` when available, else legacy `herdr`)
make hc-pin       # ensure the named hc terminal `kaiusage` (attach: hc attach kaiusage)
make source-host  # install the restricted wrapper on this (tracker) host
make dist         # complete release tarball (runtime + full source) + sha256 under dist/
```

Only the snapshot refresh changes bundled data. `make refresh` writes `data/*.json`, `data/meta.json`, and regenerates `app/src/snapshot.blood`; commit those together with the rebuilt binary and refreshed screenshots.

### Verification record

Run locally, 2027-01-01, against the final tree with Blood 0.0.19 (live
profile now points at the local tracker):

| Gate | Result |
| --- | --- |
| `blood check` | `ok: check` (0.0.19 and 0.0.23; see Toolchain pin) |
| `blood test` (native) | **53 passed, 0 failed, 0 skipped** |
| `make build` | `ok: built kaiusage.main -> ./bin/kaiusage` (release, ~1.1 MB) |
| `python3 tests/cli_test.py` | **207 checks, all pass** — CLI contract, five views at 160×44, scripted keys, periods, responsive frames at 120×36 / 100×30 / 80×24 / 60×20, exact-width lines, cells dump, fixture protocol, History headless state, `--history` |
| `python3 tests/interactive_test.py --offline` | **24 checks, all pass** — real PTY, bundled snapshot, five-tab cycle, period/metric/sort keys, help, offline refresh explanation, clean exit + alt-screen/cursor restore |
| `python3 tests/interactive_test.py` (live) | **23 checks, all pass** — `● LIVE` reached from the local tracker, `R` SYNC → LIVE refresh, all five views, help, clean exit; no helper process left behind |
| `make live-check` | fixture ok; live ok (local tracker, month calls 22,378 at 2027-01-01T20:30:45Z) |
| `python3 tests/test_connection.py` | **15 tests, all pass** — profile precedence, generic defaults, label derivation, remote quoting/tildef, SSH argv, source wrapper, doctor (human + JSON), temp-prefix installer + symlinked launch from another cwd, first-run wizard over a PTY, Herdr/hc manifest, hc pane ensure/check with stub, legacy Herdr dry-run |
| `python3 tests/test_history.py` | **10 tests, all pass** — private append/dedup, correlated gaps/corrupt lines, retention rewrite, fixture/offline no-write, clear, framed history protocol, local live archive, real PTY History tab + auto-refresh |
| `python3 tests/test_local_aiusage.py` | **10 tests, all pass** — temp SQLite fixtures: per-call OpenCode usage, Hermes aggregates, today/7d/30d/all buckets, host-agnostic labels for every discovered provider, local magpie gateway mode, Anthropic + Codex + agy quota mapping, standard-path auto-discovery, bundled tracker fallback |
| `kaiusage doctor` (installed profile) | `PASS profile / ssh client / fetch / history` |
| `make dist` + extracted install | complete release tarball + sha256 (`kaiusage-1.0.3-linux-x86_64.tar.gz`): runtime helpers + `app/` UI source + `scripts/local_aiusage.py` tracker + `vendor/batatui/` source + `integrations/herdr/ensure_hc_pane.py` |
| Visual review | existing four views + help + 100×30 compact shots; History view verified via headless cells and the live PTY test |

Tests are intentionally data-coupled to the bundled snapshot (counts, top routes, costs). If you refresh `data/`, update the few numeric assertions in `app/src/tests.blood` / `tests/cli_test.py` before committing.

## Known boundaries

- **Read-only toward the tracker.** The dashboard never writes to the tracker host, restarts services, or touches magpie config. `R` only runs `aiusage --json`. History is a local, opt-in reader-side archive; in `local` mode the reader is the tracker host, so enabling history there writes under that user's home directory. `fixture` and `offline` modes never write history.
- **History and forecasts are explicit.** History defaults off, stores `history.jsonl` at mode `0600` with per-bucket dedup and gap marks (`·`, never interpolated), and is loaded on demand only in the live dashboard. Forecasts are labelled linear-pace estimates from `holds.since` or nominal 5h/7d spans; Month, credit, exhausted or start-less windows show `projected —`. Alerts are in-TUI only and announced once per window/reset crossing.
- **Toolchain pin.** Builds and tests are verified with Blood 0.0.19 (0.0.23 also passes `blood check`). Blood 0.0.29/0.0.30 reject `vendor/batatui/src/main.blood`'s root `std.sys.Host` provide (`service_wiring`); upgrading the compiler requires a separate vendored-Batatui/workspace fix and the current 0.0.30 release adds no relevant APIs.
- **Cost is gateway cost.** `unpriced` calls are excluded from spend and called out in the attention rail / KPI card rather than guessed.
- **Local mode is machine-agnostic and dep-free.** `scripts/local_aiusage.py` merges every available source (no gateway required): a reachable local magpie gateway (`MAGPIE_GATEWAY`) is authoritative for the routes it reports, and local adapters — OpenCode per-assistant-message usage, Hermes per-session/model aggregates bucketed by `last_seen`, Claude Code transcripts, Codex session rollouts — add everything else. Every locally discovered account/quota user is host-prefixed (`<hostname>/<provider>/<identity>`) so machines with different provider logins never merge. Costs resolve source-recorded → known-free (self-hosted/`*-free`) → vendored `scripts/prices.json` token rates (refreshable via `scripts/fit_prices.py`) → honest `unpriced`, so internal routes never render as silently $0. Local quotas: Anthropic, Codex, and `agy` (Gemini Models weekly/5-hour limits via `agy usage --json`, host-prefixed by its credential user scope), plus any provider family a local gateway already reports.
- **UTC presentation.** Reset countdowns and instants are converted to UTC for unambiguous reading, regardless of the tracker host's timezone. `today` buckets still follow the tracker's local midnight.
- **Attribution honesty.** The existing `aiusage` rollup attributes spend by provider, model+account, and agent. Where two CommandCode accounts share a provider label, KAIUSAGE preserves the tracker's own disambiguated labels (`user…DdCv`, `user…3GJi`) instead of inventing attribution.
- **Live helper scope.** `R` needs password-less SSH from the machine running KAIUSAGE to the tracker host named by your profile (`KAIUSAGE_SSH_TARGET`, default alias `kaiusage-tracker`) and Python 3 on the reader host. Prefer a dedicated key, or the restricted forced-command style (`KAIUSAGE_REMOTE_COMMAND` + `scripts/kaiusage-source` on the tracker) when the viewer is someone else's machine. On the tracker host itself, use local mode (`KAIUSAGE_MODE=local`) or `python3 tools/refresh_snapshot.py --local`.
- **Terminal support.** Needs a UTF-8 terminal with truecolor, rounded box-drawing, block elements and partial blocks (e.g. Ghostty, iTerm2, WezTerm, Kitty, Windows Terminal, VS Code). Without a TTY, use `--plain`/`--cells`.
- **Vendored Batatui.** The library is experimental pre-1.0 software; pinning the source copy keeps the build reproducible against Blood 0.0.19.

## Credits and lineage

- [Batatui](https://github.com/orhun/batatui) by Orhun Parmaksız — TUI widgets, layout, terminal backend, test backend and renderer; MIT license retained in `vendor/batatui/LICENSE`.
- [Blood](https://github.com/anomalyco/blood) — the language and compiler used to build the dashboard.
- The `aiusage` tracker this dashboard was built against — the data contract and existing read-only board it visualizes; a reference copy is kept in `reference/` for traceability. KAIUSAGE works with any host exposing the same `--json` rollups (see docs/CONNECTING.md).
