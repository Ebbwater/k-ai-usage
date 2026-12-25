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
curl -fsSL https://www.ebbwater.net/tools/kaiusage/install.sh | sh -s -- --host user@tracker-host --label my-tracker --doctor
```

The hosted script bootstraps by downloading the sibling tarball
(`kaiusage-<version>-<os>-<arch>.tar.gz`), verifies its `.sha256`, and then
runs the full installer below. (`use.ai` does not work for this: it is an
unrelated live site whose `/install.sh` returns its homepage HTML.)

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
`--doctor`, `--herdr-pin`, `--uninstall [--purge-config]`.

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
| `KAIUSAGE_LOCAL_BIN` | Local `aiusage` path for `local` mode |
| `KAIUSAGE_FIXTURE_DIR` | Directory holding `{today,week,month,all}.json` for `fixture` mode |
| `KAIUSAGE_SSH_KEY` / `KAIUSAGE_SSH_PORT` / `KAIUSAGE_CONNECT_TIMEOUT` | Explicit SSH identity file, port, connect timeout |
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
# local: tracker on this machine
KAIUSAGE_MODE=local
KAIUSAGE_LOCAL_BIN=~/.local/bin/aiusage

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

## 7. Pin it in Herdr

The repo ships an optional Herdr plugin that keeps a dedicated
`KAIUSAGE` workspace present and repaints it after restarts:

```sh
# one-off pin (idempotent; refuses to type into a non-shell pane):
python3 integrations/herdr/ensure_pane.py --focus --verbose

# persistent: link the plugin so every server start re-pins it
herdr plugin link /path/to/k-ai-usage/integrations/herdr --enabled
herdr plugin action invoke kaiusage.pane.pin
herdr plugin action invoke kaiusage.pane.check
```

The pane runs `integrations/herdr/run-kaiusage.sh`, which restarts the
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
| Numbers look stale | Press `R` in the TUI, or `kaiusage doctor` to re-fetch; bundled snapshot age is shown in the footer |
| `today` is all zeros | Usually just after local midnight on the tracker host; pick `30d` or refresh later — zero states are rendered explicitly |

## 9. Security model in one paragraph

KAIUSAGE never writes to the tracker host and holds no provider secrets:
the remote side is always the read-only `aiusage --json` rollups. Ordinary
SSH mode inherits your login key's authority, so prefer a dedicated key;
restricted mode narrows that key to a single forced command via
`authorized_keys`, which is the recommended way to let other people view a
tracker's numbers. The profile file contains no secrets (targets, labels,
paths) and is written `0600` by the installer.
