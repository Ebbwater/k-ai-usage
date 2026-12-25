# aiusage — standalone AI usage + quota board

One panel for what the AI accounts are doing right now: tokens, calls and cost for
the period you pick, the busiest agents and models, and every subscription window
sorted worst-first with reset countdowns.

It reads the **magpie gateway** over local HTTP, plus the claude CLI's OAuth login
for the Anthropic subscription account:

| Source | What it gives |
| --- | --- |
| `GET /v1/magpie/usage?period=today\|7d\|30d\|all` | calls, errors, in/out/cache tokens, cost, per agent / model / account breakdown |
| `GET /v1/magpie/quotas[?refresh=1]` | per-subscription windows: % used, reset time, credit balances |
| `GET https://api.anthropic.com/api/oauth/usage` | Claude subscription windows (5 hours / 7 days / model-scoped weekly) for the claude CLI login — see [Anthropic OAuth account](#anthropic-oauth-account-added-2026-12-18) |

Same numbers as `magpie usage` and `magpie quota`, in one view. It does not touch
`~/.hermes` or the magpie config, and no secret is read or printed. The one
exception is the Anthropic OAuth account: its credentials file is read in place
and may receive a token refresh (guarded write-back, documented below).

## Use

```bash
aiusage                  # one panel, today
aiusage --watch          # repaint in place every 15s, Ctrl-C exits
aiusage --period 7d      # today | 7d | 30d | all
aiusage --brief          # one status line (status bar / pane title)
aiusage --json           # merged raw JSON for scripts
aiusage --width 72       # pin the panel width (default: terminal, capped at 100)
aiusage --no-color       # plain text (colour auto-off when stdout is not a tty)
```

Exit codes: `0` fine, `1` gateway unreachable (message on stderr, nothing invented).

### In a herdr pane

```bash
herdr                      # then open a pane and run:
aiusage --watch            # stays live; Ctrl-C restores the screen
```

`--brief` is the one-line form, e.g.:

```
AI  18.7M tok · 3,531 calls · ≈$6.01 · 6 err · worst CommandCode GOAT … 83%
```

## What it shows

```
AI USAGE  Sat 14 Nov 11:12  · today · magpie · 270ms
────────────────────────────────────────────────────────────
18.7M tok  ·  3,532 calls · ≈$6.01 · 6 err · cache read 566.6M
agents  hermes 3,318c 17.2M · hindsight 214c 1.5M
models  deepseek/deepseek-v4.1-flash 17.0M ≈$5.67 · gpt-6-luna 1.6M ≈$0.22
────────────────────────────────────────────────────────────
quota (worst first)            used        pct   reset
CommandCode GOAT user…3GJi
Credits                        ████████░░  83%       —  $57.84 / $70.00
Weekly                         ░░░░░░░░░░   2%   5d23h
5 hours                        ░░░░░░░░░░   0%       —
Codex alice · 7 days     ░░░░░░░░░░   1%    6d1h
```

- Bar and pct are **used** for that window: green < 60%, yellow 60–79%, red ≥ 80%.
- `reset` is a countdown to the window reset; `—` means magpie reports no reset time
  for that window (common for 5-hour windows read at a moment of full allowance).
- Credit windows show the balance (`$57.84 / $70.00`) instead of a countdown.
- A provider that returns an error (for example a plan that ended) is listed as a
  `no windows ·` note, never as a fabricated bar.
- `N calls have no catalog price` means magpie could not price those requests, so
  they are excluded from the cost figure instead of guessed.

## Verify

```bash
./tests/selftest.sh          # width fit, JSON shape, gateway-down path
./tests/watch-signal-test.sh # alt-screen enter/exit on SIGINT and SIGTERM
```

## Install

`~/.local/bin/aiusage` is a symlink to `aiusage.py` in this directory.
Stdlib only, no build step, no service: it is a read of a running gateway.

`MAGPIE_GATEWAY` overrides the gateway address (default `http://127.0.0.1:3425`).

## Rust implementation (live in the herdr pane since 2026-12-16)

`rust/` contains `aiusage-rs`, a Rust port of `aiusage.py` now serving the
`AI Usage` herdr pane via the `~/.local/bin/aiusage` symlink. Differences
from the Python board:

- Terminal size is re-queried every frame; the panel fills the pane
  (two columns at >=140 cols, stacked below) instead of a fixed
  100-column block. Height-aware: all quota windows, agents, models,
  accounts, balances (previously dropped), an hourly calls sparkline,
  and a 7d mini-line.
- CommandCode monthly (Credits) reset is fetched pane-side from
  `/alpha/billing/subscriptions` (`currentPeriodEnd`) in a background
  thread, cached 10 minutes, matched to quota entries by key suffix.
  Keys are read in-place from `~/.commandcode/auth.json` and
  `~/.config/magpie/providers.json` (provider `commandcode`); fetched
  via curl with the config on stdin — keys never appear in argv or
  output. Magpie does not emit this reset today, hence the direct read.

Build: `cd rust && CARGO_BUILD_JOBS=4 ~/.cargo/bin/cargo build --release`
Tests: `cargo test --release` (grouping/balances/alpha-reset fixtures,
countdown/human/sparkline units).

Revert to Python: `ln -sf ~/workspace/ai-usage-board/aiusage.py ~/.local/bin/aiusage`
then restart the pane process (Ctrl-C in the pane; `run-aiusage.sh` relaunch
picks the symlink up).

Hermes-direct providers (by design bypassing magpie, e.g. `gpt-6.3-astra-900k`
via `openai-codex`) are collected read-only from `~/.hermes/state.db`
(`session_model_usage`, today, `billing_provider != 'magpie'`): their tokens
and calls merge into the headline totals, the unified models list (provider
tags, `≈—` unpriced, `≈$X+` when mixed), and the hermes agent line; a
per-profile breakout section remains. Direct costs are recorded as
0/included, so headline cost stays magpie-only and is labelled as such.
The merged brief line is also published to the herdr pane title (OSC 2)
on the data cadence. Override DB path with `HERMES_STATE_DB`.

Update 2026-12-16 (later): the board is back on Python (`aiusage.py`, this
file), reorganized around account blocks: severity-sorted accounts with
pace ticks and projected-empty dates, an attention strip, KPI band, hourly
chart, unified models, hermes-direct merged into totals, and the coming-up
strip by window class (5 hours | week | month). The Rust port in `rust/`
(visual equivalents) is shelved as fallback — point the symlink at
`rust/target/release/aiusage-rs` to use it. Original Python kept as
`aiusage.py.orig442.bak`. `tests/selftest.sh` passes unmodified (9/9);
watch INT/TERM alt-screen restore verified. A future port to a ratatui
TUI in the style of basalt-tui remains possible once this design settles.

## Anthropic OAuth account (added 2026-12-18)

The claude CLI's subscription login (`~/.claude/.credentials.json` →
`claudeAiOauth`) is shown as an **Anthropic** account block next to the magpie
quotas — magpie has no native support for it (its hidden `claude` provider
emits no quota windows), so the board reads it directly:

- Windows come from `GET https://api.anthropic.com/api/oauth/usage`: the 5-hour
  session window, the 7-day all-models window, and any model-scoped weekly
  windows (rendered `7 days · <model>`, e.g. `7 days · Fable`). Same bar / pct /
  pace tick / reset countdown as every other block, and they join the attention
  strip and coming-up resets. The endpoint reports rate-limit state only — no
  tokens or cost for this account.
- **Token refresh.** The stored access token expires (~8 h). When it has, the
  board refreshes it exactly the way the claude CLI does:
  `POST https://platform.claude.com/v1/oauth/token` with Claude Code's public
  client id and the stored refresh token. Anthropic **rotates** the refresh
  token on every refresh, so the new tokens are written back to
  `.credentials.json` atomically — but only if the file is byte-identical to
  what was read moments earlier, so a concurrent claude session always wins.
  Tokens are never printed or logged. If refresh fails (revoked/expired refresh
  token), the block shows `no windows · auth expired … run claude to
  re-authenticate` — nothing invented.
- **Rate limits.** The usage endpoint answers HTTP 429 under bursts, so results
  — including errors — are cached for 5 minutes in-process and across processes
  at `~/.cache/aiusage/anthropic-oauth.json`. A rate-limited stretch shows the
  note instead of storming the endpoint.
- No claude login on the machine → the account is silently skipped; a logged-out
  or malformed credentials file degrades to a note, never a fabricated bar.

Overrides: `CLAUDE_CREDENTIALS` (path), `ANTHROPIC_USAGE_DISABLE=1` (skip the
source entirely), `ANTHROPIC_CACHE_FILE`, and `ANTHROPIC_TOKEN_URL` /
`ANTHROPIC_USAGE_URL` (test hooks). `tests/selftest.sh` covers the limits-array
mapping, the suffixed-name window spans, the write-back guard, and the live
entry in `--json`. Pre-change file kept as `aiusage.py.bak-anthropic-20261218`.
