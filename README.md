# KAIUSAGE — AI usage dashboard (Blood + Batatui)

A frontier-grade terminal dashboard for any host running an `aiusage`-compatible tracker (the `--json` rollup command used here), built with [Batatui](https://github.com/orhun/batatui) and [Blood](https://github.com/anomalyco/blood). Point it at your own tracker — over SSH, locally, or offline — in about a minute (see [docs/CONNECTING.md](docs/CONNECTING.md)).

It turns the tracker's `--json` rollups into an interactive, responsive four-view command center: spend and token pulse charts, sortable model routes with a selected-route dossier, worst-first subscription quotas with reset runways, and agent/account economics. The binary ships with a bundled snapshot and can refresh all four periods live from your tracker host over one SSH connection with `R`.

![KAIUSAGE Overview](docs/screenshots/overview.png)

## Try it

```sh
# one line (Ebbwater mirror: installer + tarball hosted on ebbwater.net):
curl -fsSL https://www.ebbwater.net/tools/kaiusage/install.sh | sh -s -- --host user@tracker-host --label my-tracker --doctor

# ...or from a checkout / release tarball:
./install.sh --host user@tracker-host --label my-tracker   # writes a connection profile
kaiusage doctor                                            # validate + one live fetch
kaiusage                                                   # dashboard (also: ./kaiusage from the repo)

./kaiusage --offline        # bundled snapshot only, no helper
./kaiusage --help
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
| `1` `2` `3` `4` | Jump to Overview / Models / Quotas / Agents |
| `Tab` / `Shift-Tab`, `←` / `→` | Next / previous view |
| `P` / `Shift-P` | Cycle period: Today → 7D → 30D → All (and back) |
| `C` | Overview: cycle chart metric Calls → Tokens → Spend → Errors |
| `S` | Models: cycle sort Spend → Calls → Tokens → Errors |
| `J` / `K` or `↓` / `↑` | Move selection (Models routes, Agents, Quotas scroll) |
| `G` / `g` | Last / first row |
| `R` | Refresh all four rollups live from your tracker host |
| `?` | Toggle help; `J`/`K` scroll it, `Esc` closes it |
| `Q` / `Esc` / `Ctrl-C` | Quit (Esc closes the help dialog first) |

While a live refresh is in flight the header shows an animated `SYNC` badge; it becomes `● LIVE` on success, or falls back to `● SNAPSHOT` with a readable error in the status bar if SSH or the helper fails. The last good data is never discarded.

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
| `--tab overview\|models\|quotas\|agents` | Opening view. |
| `--metric calls\|tokens\|cost\|errors` | Opening pulse metric. |
| `--sort cost\|calls\|tokens\|errors` | Model table sort. |
| `--select N` | Preselect row N on Models and Agents. |
| `--keys a,b,c` | Scripted keys: `tab`, `backtab`, `up`, `down`, `left`, `right`, `enter`, `esc`, `space`, or literal characters. `R` only works interactively. |
| `--offline` | Interactive launch without the live helper. |
| `--doctor` / `doctor` | Validate the connection profile and fetch once (`--doctor-json` for machine-readable output). |

Connection settings live in a profile file (`~/.config/kaiusage/kaiusage.env`,
override with `KAIUSAGE_CONFIG`): `KAIUSAGE_MODE=ssh|local|fixture|offline`,
`KAIUSAGE_SSH_TARGET`, `KAIUSAGE_SOURCE_LABEL`, `KAIUSAGE_REMOTE_BIN`,
`KAIUSAGE_REMOTE_COMMAND` (restricted-key forced command), `KAIUSAGE_LOCAL_BIN`.
Environment variables and CLI flags override the file. See
[docs/CONNECTING.md](docs/CONNECTING.md).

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
    quotas.blood           severity cards, masonry layout, compact cards, upcoming resets
    agents.blood           derived efficiency, agent leaderboard, account ledger, forensics
    model.blood            Dashboard state, keys, rankings, quota-card/analysis derivation
    data.blood             std.Json structs for aiusage output + live payload
    fmt.blood              formatting, clipping, RFC 3339 parsing/countdowns, money/human units
    theme.blood            KAIUSAGE palette, severity/heat/provider/agent colors
    ui.blood               panels, KPI cards, chips, meters, rails, hints, modal primitives
    snapshot.blood         generated: four embedded snapshot JSON strings
    tests.blood            48 Blood tests (data, math, keys, rankings, render matrix, live decode)
data/                      today.json, week.json, month.json, all.json, meta.json
docs/screenshots/          README renders generated from the real binary
reference/                 original aiusage tracker README + source (data contract lineage)
scripts/live_snapshot.py   profiled fetch helper: ssh/local/fixture/offline, --serve, --doctor, --print-config
scripts/kaiusage-source    restricted source-host wrapper (SSH forced command)
scripts/install-source-host.sh  installs the wrapper + optional authorized_keys line
install.sh                 client installer: prefix copy, command link, profile writer
config/kaiusage.env.example  annotated connection-profile template
integrations/herdr/        idempotent Herdr pin (ensure_pane.py + plugin manifest + restart loop)
docs/CONNECTING.md         standard connect guide: profiles, SSH alias, restricted keys, Herdr
tools/                     gen_snapshot.py, refresh_snapshot.py, screenshots.py, render_png.py
tests/                     cli_test.py (black-box), interactive_test.py (PTY + pyte)
vendor/batatui/            Batatui source, license and package manifest
kaiusage                   POSIX launcher → bin/kaiusage
bin/kaiusage               compiled release binary (~1.1 MB)
```

Design decisions worth knowing:

- **No runtime dependencies beyond `python3` and `ssh`** for live refresh. Headless rendering, `--offline`, and the bundled snapshot need neither.
- **One source of truth per derived number.** `model.blood` owns all aggregates; the four screen modules only draw.
- **Hand-drawn pulse chart.** Bars use eighth-block glyphs, a centred layout that adapts to 7 / 11 / 24 / 30 buckets, quiet dotted grid lines, a bright in-progress bucket, and an automatic fallback from chunky 2-column bars to 1-column bars for 30-day views.
- **Severity is consistent.** Mints and teal mean healthy, amber 60–79%, orange 80–94%, rose ≥95% (critical) and `EXHAUSTED` at 100%. The same scale drives bars, card titles, attention rails and upcoming resets.
- **Information density with air.** The 160×44 overview intentionally keeps five KPI cards at 5 rows rather than 6: title chip, value, context, sparkline, border. Panels use gaps and hairline borders rather than heavy nested boxes.
- **Truthful empty and error states.** Zero periods, missing attribution, unpriced calls, auth failures, missing reset stamps, and rollups with no future resets all have dedicated copy and layouts.

## Build, test, refresh

Prerequisites to rebuild: Blood **0.0.19** at `~/.blood/bin/blood`, Clang/LLD 16+, GNU Make, Python 3, and `pyte` + Pillow for the optional PNG/interactive tests.

```sh
make build        # blood build --release → bin/kaiusage
make test         # 48 native Blood tests
make verify       # check + test + build + CLI black-box tests + PTY tests (offline and live)
make refresh      # fetch fresh four-period snapshot from your tracker host, regenerate snapshot.blood, rebuild
make screenshots  # regenerate docs/screenshots from the built binary
make live-check   # fixture parse + one live fetch sanity check
make install      # ./install.sh into ~/.local/kaiusage + ~/.local/bin/kaiusage
make doctor       # kaiusage doctor (profile validation + one fetch)
make herdr-pin    # idempotently pin/focus the KAIUSAGE Herdr workspace
make source-host  # install the restricted wrapper on this (tracker) host
make dist         # release tarball + sha256 under dist/
```

Only the snapshot refresh changes bundled data. `make refresh` writes `data/*.json`, `data/meta.json`, and regenerates `app/src/snapshot.blood`; commit those together with the rebuilt binary and refreshed screenshots.

### Verification record

Run locally, 2026-12-25, against the final tree:

| Gate | Result |
| --- | --- |
| `blood check` | `ok: check` |
| `blood test` (native) | **48 passed, 0 failed, 0 skipped** |
| `make build` | `ok: built kaiusage.main -> ./bin/kaiusage` (release, ~1.1 MB) |
| `python3 tests/cli_test.py` | **166 checks, all pass** — CLI contract, 160×44 views, scripted keys, periods, responsive frames at 120×36 / 100×30 / 80×24 / 60×20, exact-width lines, cells dump, fixture protocol |
| `python3 tests/interactive_test.py --offline` | **20 checks, all pass** — real PTY, bundled snapshot, tab/period/metric/sort keys, help, offline refresh explanation, clean exit + alt-screen/cursor restore |
| `python3 tests/interactive_test.py` (live) | **22 checks, all pass** — `● LIVE` reached, `R` SYNC → LIVE refresh, all views, help, clean exit; no helper process left behind |
| `make live-check` | fixture ok; live ok (tracker host, month calls 80,351 at 2026-12-25T08:13:16Z) |
| `python3 tests/test_connection.py` | **13 tests, all pass** — profile precedence, generic defaults, label derivation, remote quoting/tildef, SSH argv, source wrapper, doctor (human + JSON), temp-prefix installer + symlinked launch from another cwd, Herdr manifest/dry-run |
| `kaiusage doctor` (installed profile) | `PASS profile / ssh client / fetch: tracker-host month calls=80,351` |
| `make dist` + extracted install | tarball + sha256 written; extracted tree installs to a temp prefix, fixture doctor passes, linked command renders from an unrelated cwd |
| Visual review | all four views + help + 100×30 compact shots reviewed as true-color PNGs from the real cell output (`docs/screenshots/`) |

Tests are intentionally data-coupled to the bundled snapshot (counts, top routes, costs). If you refresh `data/`, update the few numeric assertions in `app/src/tests.blood` / `tests/cli_test.py` before committing.

## Known boundaries

- **Read-only by design.** The dashboard never writes to the tracker host, restarts services, or touches magpie config. `R` only runs `aiusage --json`.
- **Cost is gateway cost.** `unpriced` calls are excluded from spend and called out in the attention rail / KPI card rather than guessed.
- **UTC presentation.** Reset countdowns and instants are converted to UTC for unambiguous reading, regardless of the tracker host's timezone. `today` buckets still follow the tracker's local midnight.
- **Attribution honesty.** The existing `aiusage` rollup attributes spend by provider, model+account, and agent. Where two CommandCode accounts share a provider label, KAIUSAGE preserves the tracker's own disambiguated labels (`user…DdCv`, `user…3GJi`) instead of inventing attribution.
- **Live helper scope.** `R` needs password-less SSH from the machine running KAIUSAGE to the tracker host named by your profile (`KAIUSAGE_SSH_TARGET`, default alias `kaiusage-tracker`) and Python 3 on the reader host. Prefer a dedicated key, or the restricted forced-command style (`KAIUSAGE_REMOTE_COMMAND` + `scripts/kaiusage-source` on the tracker) when the viewer is someone else's machine. On the tracker host itself, use local mode (`KAIUSAGE_MODE=local`) or `python3 tools/refresh_snapshot.py --local`.
- **Terminal support.** Needs a UTF-8 terminal with truecolor, rounded box-drawing, block elements and partial blocks (e.g. Ghostty, iTerm2, WezTerm, Kitty, Windows Terminal, VS Code). Without a TTY, use `--plain`/`--cells`.
- **Vendored Batatui.** The library is experimental pre-1.0 software; pinning the source copy keeps the build reproducible against Blood 0.0.19.

## Credits and lineage

- [Batatui](https://github.com/orhun/batatui) by Orhun Parmaksız — TUI widgets, layout, terminal backend, test backend and renderer; MIT license retained in `vendor/batatui/LICENSE`.
- [Blood](https://github.com/anomalyco/blood) — the language and compiler used to build the dashboard.
- The `aiusage` tracker this dashboard was built against — the data contract and existing read-only board it visualizes; a reference copy is kept in `reference/` for traceability. KAIUSAGE works with any host exposing the same `--json` rollups (see docs/CONNECTING.md).
