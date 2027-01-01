# Connecting KAIUSAGE to a tracker host

KAIUSAGE is a *viewer*. The numbers come from an existing `aiusage` command
that emits `--json` rollups (`today`, `7d`, `30d`, `all`) plus quota data.
This guide standardizes how a dashboard machine reaches that command so
anyone can point it at their own tracker in about two minutes.

There are four connection modes. Pick the one that matches your situation:

| Mode | When | Needs |
| --- | --- | --- |
| `ssh` (default) | The tracker runs on another host you can SSH to | SSH key + `aiusage` on the remote PATH |
| `local` | The tracker runs on this same machine | A local `aiusage` binary |
| `fixture` | Demo/tests/offline development | A `data/` directory with four JSON files |
| `offline` | Just the bundled snapshot | Nothing |

## 1. Install the client

One line (EW mirror — the installer and release tarball are hosted on the
Ebbwater site, so no GitHub credentials are needed):

```sh
# interactive first-time wizard (local / SSH / offline + doctor):
curl -fsSL https://www.ebbwater.net/tools/kaiusage/install.sh | sh

# non-interactive remote setup:
curl -fsSL https://www.ebbwater.net/tools/kaiusage/install.sh | sh -s -- --host user@tracker-host --label my-tracker
```

The hosted script bootstraps by downloading the sibling tarball
(`kaiusage-<version>-<os>-<arch>.tar.gz`), verifies its `.sha256`, and then
runs the full installer below. (`use.ai` does not work for this: it is an
unrelated live site whose `/install.sh` returns its homepage HTML.)

On a terminal with no existing profile and no connection flags, `install.sh`
opens a first-run wizard on `/dev/tty` (so it works through `curl | sh`). It
asks local machine tracker / remote SSH / offline, label, whether to enable the
local history archive, and whether to pin a persistent `hc`/`herdr` pane. It
writes `~/.config/kaiusage/kaiusage.env`, installs, and runs `doctor`
automatically; `--no-doctor` skips the check and `--force-config` overwrites an
existing profile. In non-interactive use, pass `--mode`/`--host`/`--label`
flags explicitly.

From a checkout (or an extracted release tarball):

```sh
./install.sh --host user@tracker-host --label my-tracker
~/.local/bin/kaiusage doctor
~/.local/bin/kaiusage
```

`install.sh` copies the runtime tree to `~/.local/kaiusage`, links
`~/.local/bin/kaiusage` to it, and writes a profile to
`~/.config/kaiusage/kaiusage.env` (mode `0600`, never overwritten unless
`--force-config`). Useful flags: `--mode local|fixture|offline`,
`--remote-bin PATH`, `--remote-command CMD`, `--ssh-key` is set via the
profile (below), `--prefix DIR`, `--bin-dir DIR`, `--rebuild`,
`--no-doctor`, `--hc-pin`/`--herdr-pin`, `--uninstall [--purge-config]`.

The launcher resolves symlinks and loads the profile, so the linked command
works from any directory and in any shell. Directly invoking
`bin/kaiusage` also works from the install root; from elsewhere, set
`KAIUSAGE_HOME` (and optionally `KAIUSAGE_HELPER`) so it can find the helper.

## 2. The profile file

`~/.config/kaiusage/kaiusage.env` is a conservative `KEY=VALUE` file
(comments and quotes allowed; it is parsed, not executed, by the helper).
Precedence is **CLI flags > environment > profile file > defaults**.

```ini
KAIUSAGE_MODE=ssh
KAIUSAGE_SOURCE_LABEL=my-tracker
KAIUSAGE_SSH_TARGET=kaiusage-tracker
KAIUSAGE_REMOTE_BIN=aiusage
```

| Key | Meaning |
| --- | --- |
| `KAIUSAGE_MODE` | `ssh` \| `local` \| `fixture` \| `offline` |
| `KAIUSAGE_SOURCE_LABEL` | Display name in the header/footer/status (default: derived from target/hostname) |
| `KAIUSAGE_SSH_TARGET` | SSH alias or `user@host` (default `kaiusage-tracker`) |
| `KAIUSAGE_REMOTE_BIN` | `aiusage` command/path on the tracker host; `aiusage` resolves via remote `PATH`, falling back to `~/.local/bin/aiusage` |
| `KAIUSAGE_REMOTE_COMMAND` | Single forced-command wrapper on the tracker host (restricted-key style); takes precedence over `KAIUSAGE_REMOTE_BIN` |
| `KAIUSAGE_LOCAL_BIN` | Local tracker path for `local` mode; defaults to the bundled `scripts/local_aiusage.py` when unset/placeholder |
| `KAIUSAGE_FIXTURE_DIR` | Directory holding `{today,week,month,all}.json` for `fixture` mode |
| `KAIUSAGE_SSH_KEY` / `KAIUSAGE_SSH_PORT` / `KAIUSAGE_CONNECT_TIMEOUT` | Explicit SSH identity file, port, connect timeout |
| `KAIUSAGE_HISTORY_ENABLED` | `1` opts in to the local history archive (default `0`; never written in `fixture`/`offline` modes) |
| `KAIUSAGE_HISTORY_DIR` | Optional override for the history directory (default `$XDG_DATA_HOME/kaiusage/history/<label>` or `~/.local/share/...`) |
| `KAIUSAGE_HISTORY_RETENTION_DAYS` | Days kept in the local history archive (default `90`, 1–3650) |
| `KAIUSAGE_AUTO_REFRESH_SECS` | Auto-refresh interval in seconds for the live TUI (`0` = manual `R` only) |
| `KAIUSAGE_CONFIG` | Profile path override (default `~/.config/kaiusage/kaiusage.env`) |
| `KAIUSAGE_HELPER` / `KAIUSAGE_HOME` | Advanced: helper script / install root overrides used by the launcher |

Inspect the effective profile at any time:

```sh
kaiusage doctor                # validate + one real fetch, human-readable
kaiusage doctor --doctor-json  # machine-readable report
python3 scripts/live_snapshot.py --print-config
```

`doctor` exits non-zero on the first failing check and prints the failing
step (missing SSH client, unreachable host, missing binary, malformed JSON),
which is the fastest way to debug a new connection.

## 3. Ordinary SSH (your own key, tracker on another host)

Give the tracker host a stable alias in `~/.ssh/config`:

```sshconfig
Host kaiusage-tracker
    HostName tracker.example.com
    User you
    IdentityFile ~/.ssh/id_ed25519_kaiusage
    IdentitiesOnly yes
```

Generate a dedicated key if you do not want to reuse your login key:

```sh
ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519_kaiusage -C kaiusage-client
ssh-copy-id -i ~/.ssh/id_ed25519_kaiusage.pub <user>@<tracker-host>
```

Then `KAIUSAGE_SSH_TARGET=kaiusage-tracker` (the default) just works.
The dashboard runs the four `aiusage --json` reads concurrently in one SSH
connection; a slow or missing host never blocks startup on the bundled
snapshot, it only delays the `● LIVE` badge.

> Trust note: with an ordinary login key, the dashboard host can run
> anything the remote account can. Use the restricted style below when the
> viewer is someone else's machine.

## 4. Restricted keys (recommended for sharing access)

The tracker host can expose exactly one command — the four-period snapshot
— and nothing else:

On the **tracker host**:

```sh
# from this repo, on the machine that runs aiusage:
scripts/install-source-host.sh --pubkey-file ~/kaiusage-client.pub --install-key
```

That installs `scripts/kaiusage-source` as `~/.local/bin/kaiusage-source`
and appends one line to `~/.ssh/authorized_keys`:

```text
restrict,command="/home/USER/.local/bin/kaiusage-source" ssh-ed25519 AAAA... kaiusage-client
```

`kaiusage-source` ignores whatever command SSH asks for, resolves the local
`aiusage` binary (override with `KAIUSAGE_SOURCE_BIN` on the tracker host),
runs the four period reads in parallel, and emits the same marker protocol
the dashboard already understands. The key cannot open shells, forward
ports (`restrict`), or run anything else.

On the **client**, use the forced-command style in the profile:

```ini
KAIUSAGE_MODE=ssh
KAIUSAGE_SOURCE_LABEL=my-tracker
KAIUSAGE_SSH_TARGET=kaiusage-tracker
KAIUSAGE_REMOTE_COMMAND=kaiusage-source
```

`KAIUSAGE_REMOTE_COMMAND` must be a single command path/name with no
arguments; it is quoted before being sent over SSH.

## 5. Local and fixture modes

```ini
# local: tracker on this machine (bundled local_aiusage.py is the default)
KAIUSAGE_MODE=local
KAIUSAGE_SOURCE_LABEL=this-host
# KAIUSAGE_LOCAL_BIN=~/.local/kaiusage/scripts/local_aiusage.py
# KAIUSAGE_LOCAL_BIN=~/.local/bin/aiusage   # if you have a native aiusage here

# fixture: a captured data/ directory, no network at all
KAIUSAGE_MODE=fixture
KAIUSAGE_FIXTURE_DIR=/path/to/data
```

Or one-off without a profile:

```sh
kaiusage --offline                                   # bundled snapshot
python3 scripts/live_snapshot.py --local             # merged JSON to stdout
python3 scripts/live_snapshot.py --fixture data      # merged fixture JSON
python3 tools/refresh_snapshot.py --local            # rebuild data/ + snapshot.blood locally
```

## 5b. Local history, forecasts and auto-refresh (v2)

History is **opt-in** and local to the reader:

```ini
KAIUSAGE_HISTORY_ENABLED=1
# optional overrides
# KAIUSAGE_HISTORY_DIR=~/.local/share/kaiusage/history/my-tracker
# KAIUSAGE_HISTORY_RETENTION_DAYS=90
# KAIUSAGE_AUTO_REFRESH_SECS=0
```

- Records are appended to `history.jsonl` under the history directory with mode
  `0600` (directory `0700`), using a lock for concurrent TUI instances and
  atomic rewrite for retention pruning. Each capture stores compact projected
  daily/hourly series, totals and raw quota observations (provider, account
  label, window, used/remaining, reset, `holds_since`).
- Unlike the tracker fetch, this is a local write on the **reader** host. In
  `local` mode the reader is the tracker host, so enabling history there writes
  under that user's home directory. `fixture` and `offline` modes never write.
- `5 HISTORY` loads the archive on demand from the live helper (`history\n`
  command, framed as `{"kind":"history",...}`); headless/offline renders show
  only an explanatory empty state. Gaps are rendered as `·`, never interpolated.
- Quota cards show a linear-pace projection (`projected 92% at reset (pace)`)
  using `holds.since` when present or the nominal 5h/7d span; `Month`, credit
  windows, exhausted windows and windows without a start/reset show `—`.
- The archive can be inspected/cleared without touching the tracker:
  `kaiusage --history`, `kaiusage --history-clear [--force]` (or the same
  flags on `scripts/live_snapshot.py`).
- `KAIUSAGE_AUTO_REFRESH_SECS` makes the live TUI request one refresh at a time
  through the existing helper pipe. Alerts are in-TUI status/attention-rail
  notices, announced once per `(group, window, reset)` crossing; no webhooks or
  desktop notifications.

## 5c. Machine-agnostic local tracker (`local_aiusage.py`)

For any machine with local agent/provider state, `local` mode can use the
bundled local tracker (the default when `KAIUSAGE_LOCAL_BIN` is unset):

```ini
KAIUSAGE_MODE=local
KAIUSAGE_SOURCE_LABEL=my-machine
# optional: KAIUSAGE_LOCAL_BIN=/path/to/custom/aiusage
```

`scripts/local_aiusage.py` discovers sources automatically and never writes to
the tracker host. Sources are **merged, not either/or**, and no gateway is
required:

- **Adapters:** a reachable local magpie gateway (`MAGPIE_GATEWAY`, default
  `http://127.0.0.1:3425`, answering `/v1/magpie/usage` + `/v1/magpie/quotas`)
  is authoritative for the provider/model routes it reports; local adapters
  add every route the gateway does not cover, so totals never double-count.
  Set `KAIUSAGE_LOCAL_GATEWAY_DISABLE=1` to force local-only mode.
- **Local agent state:** OpenCode `opencode.db` under `$XDG_DATA_HOME/opencode`
  / `~/.local/share/opencode` (per-call tokens/timing), Hermes `state.db` and
  `auth.json` under `$HERMES_HOME` / `~/.hermes` (per-session/model aggregates
  bucketed by `last_seen`, estimated cost when recorded), Claude Code
  transcripts under `~/.claude/projects/**/*.jsonl` (per-call usage blocks;
  `KAIUSAGE_CLAUDE_PROJECTS_DIR` overrides), and Codex session rollouts under
  `~/.codex/sessions/**/rollout-*.jsonl` (`token_count` last-usage records;
  `KAIUSAGE_CODEX_SESSIONS_DIR` overrides). Claude credentials/account and
  Codex `auth.json` still provide quota identities.
- **Dep-free pricing:** agent state usually records tokens but no cost
  (OpenCode stores `cost: 0`), so each event's cost resolves as: source cost
  > 0 → known-free (`*-free` models, Ollama, `KAIUSAGE_FREE_PROVIDERS`, and
  OpenCode providers configured with a private/loopback baseURL — self-hosted
  model servers) → the vendored `scripts/prices.json` token price table
  (per-1M input/output/cache rates; reasoning bills at the output rate) →
  honest `unpriced` (counted in the unpriced total and excluded from spend,
  never a silent $0). Provider-prefixed and variant ids (`commandcode/
  deepseek/…-fast`, `gpt-…-900k`) canonicalize to their price family. The
  snapshot `notes` carry a `cost sources` line counting calls per resolution.
  Refresh the table from any gateway snapshots with
  `python3 scripts/fit_prices.py <aiusage-json...>`, or point
  `KAIUSAGE_PRICES_JSON` at your own table (same `{"models": {…}}` shape).
- **Local quotas:** Anthropic OAuth (`~/.claude/.credentials.json`), Codex
  ChatGPT usage (`~/.hermes/auth.json` or `~/.codex/auth.json`), and `agy`
  (`agy usage --json`; Gemini Models weekly/5-hour limits) are fetched with
  per-host caches; if a local gateway already reports that provider family,
  the gateway entry wins. `AGY_BIN`, `AGY_SCOPE_FILE`, `AGY_CACHE_FILE`, and
  `AGY_USAGE_DISABLE=1` override agy discovery/behavior.
- **Differentiation:** every locally discovered account/quota user is prefixed
  `<hostname>/<provider>/<identity>`, e.g. `node-a/codex/a1b2c3d4`,
  `node-a/anthropic/<email>`, `node-a/opencode-go/<credential-label>`,
  `node-a/opencode/magpie`. Hosts with different logins on the same provider
  therefore never merge. Override the host label with `AIUSAGE_LOCAL_HOST`.

Native `aiusage` can still be used with `KAIUSAGE_LOCAL_BIN=/path/to/aiusage`;
keep separate profile files (selected with `KAIUSAGE_CONFIG=... kaiusage`) to
switch between a local tracker and a remote tracker.

## 6. Keeping the Ebbwater mirror in sync

The public one-liner is served from `site/tools/kaiusage/` in the
`Ebbwater/ebbwater` repo (Azure Static Web Apps, `app_location` is `site/`).
On each release: run `make dist`, copy `install.sh`, the tarball, and its
`.sha256` into that directory on a branch, open a PR (the SWA preview check
deploys a preview environment), merge, and verify production with:

```sh
curl -fsSL https://www.ebbwater.net/tools/kaiusage/install.sh | head -3
curl -fsSL https://www.ebbwater.net/tools/kaiusage/kaiusage-<version>-<os>-<arch>.tar.gz.sha256
```

The GitHub release on `Ebbwater/k-ai-usage` remains the canonical source;
the installer tries the Ebbwater mirror first and falls back to GitHub.

## 7. Pin it in Herdr / hc (herdr-core)

The repo ships both pane paths. With modern `hc` (herdr-core), the pane is a
named persistent terminal `kaiusage`:

```sh
# from a checkout or tarball:
python3 integrations/herdr/ensure_hc_pane.py --verbose   # ensure background terminal
python3 integrations/herdr/ensure_hc_pane.py --attach    # ensure + attach now
hc attach kaiusage                                       # attach from any terminal later
# or:
make hc-pin
./install.sh --mode local --hc-pin   # install + ensure the pane in one step
```

`ensure_hc_pane.py` starts `integrations/herdr/run-kaiusage.sh` with
`hc run --bg --no-parent --outlive-parent --keep`, so the pane survives the
caller, restarts the dashboard if it exits, and can be reattached with
`hc attach kaiusage`. `--check` exits nonzero when it is not running;
`--dry-run` prints the command.

Legacy `herdr` workspaces are still supported (and `--herdr-pin` selects the
`hc` path automatically when `hc` is on PATH):

```sh
python3 integrations/herdr/ensure_pane.py --focus --verbose
herdr plugin link /path/to/k-ai-usage/integrations/herdr --enabled
herdr plugin action invoke kaiusage.pane.pin
herdr plugin action invoke kaiusage.pane.check
```

Both paths run `integrations/herdr/run-kaiusage.sh`, which restarts the
dashboard if it exits, so the pinned pane never degrades into a bare shell.
`ensure_pane.py --check` reports `running` / `not running` / `skipped`
without changing anything; `--dry-run` prints the plan.

## 8. Troubleshooting

| Symptom | Check |
| --- | --- |
| Badge stuck on `● SNAPSHOT` | `kaiusage doctor` — it names the failing step; the footer status line carries the same error |
| `ssh: Could not resolve hostname kaiusage-tracker` | No such SSH alias yet: add one ( §3) or set `KAIUSAGE_SSH_TARGET=user@host` |
| `Permission denied (publickey)` | Key not authorized on the tracker, or wrong `KAIUSAGE_SSH_KEY`; test with `ssh -o BatchMode=yes <target> true` |
| Restricted key gets a shell / full payload unexpectedly | The authorized_keys line must use `restrict,command="...kaiusage-source"`; reinstall with `scripts/install-source-host.sh` |
| `aiusage binary not found` remotely | Set `KAIUSAGE_REMOTE_BIN` to the absolute path on the tracker, or `KAIUSAGE_SOURCE_BIN` on the tracker host for the wrapper |
| Wrong display name in the header | Set `KAIUSAGE_SOURCE_LABEL` in the profile or environment |
| Numbers look stale | Press `R` in the TUI (or set `KAIUSAGE_AUTO_REFRESH_SECS`), or `kaiusage doctor` to re-fetch; bundled snapshot age is shown in the footer |
| History tab says disabled | Set `KAIUSAGE_HISTORY_ENABLED=1`, refresh the live dashboard, then open `5 HISTORY` |
| History tab is empty in `--offline` | History is only read from the live helper on demand; start the dashboard without `--offline` |
| `today` is all zeros | Usually just after local midnight on the tracker host; pick `30d` or refresh later — zero states are rendered explicitly |

## 9. Security model in one paragraph

KAIUSAGE never writes to the tracker host and holds no provider secrets:
the remote side is always the read-only `aiusage --json` rollups. Ordinary
SSH mode inherits your login key's authority, so prefer a dedicated key;
restricted mode narrows that key to a single forced command via
`authorized_keys`, which is the recommended way to let other people view a
tracker's numbers. The profile file contains no secrets (targets, labels,
paths) and is written `0600` by the installer.
