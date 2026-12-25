# Sharing KAIUSAGE with the Blood community

Status: kit prepared, nothing posted yet. One decision remains (step 1).

## Where the community is

- **Blood Discord** — https://discord.gg/blood-lang (primary community;
  the Blood repo has GitHub Discussions disabled)
- **Batatui repo** — https://github.com/orhun/batatui (`APPS.md` gallery +
  issues/PRs are the Batatui sharing surface)
- **Blood packages** — once public, anyone can add it with
  `blood pkg add github:Ebbwater/k-ai-usage@v1.0.0`
- **Ebbwater site** — already hosts the one-line installer for anyone to
  try without a GitHub account

## Before posting (checklist)

1. **Decide visibility.** The repo is currently private. The tip snapshot
   is sanitized as of v1.0.1 (`python3 tools/sanitize_snapshot.py` →
   `demo-data/`, swapped into `data/`, regenerated, rebuilt; `grep -i <owner-name>
   data/` is empty at the tip, and the Ebbwater mirror + release assets are
   the sanitized v1.0.1 builds). **But git history before v1.0.1 still
   contains the real snapshot.** Before flipping public, rewrite history
   (orphan commit from the sanitized tip) or create a fresh public repo
   from the sanitized tree — do not just flip visibility.
   - flip public only after the history rewrite:
     `gh repo edit Ebbwater/k-ai-usage --visibility public --accept-visibility-change-concepts`
2. Tag/release `v1.0.0` already exists; re-run `make dist` if the tree changed.
3. Demo asset: `docs/demo.gif` (5 frames from the real screenshots,
   `python3 tools/make_gif.py` to regenerate).

## Draft: Discord post (#showcase or equivalent)

> Built **KAIUSAGE** — a Batatui dashboard for our team's `aiusage` tracker
> (spend/tokens/calls, quota runways with reset countdowns, per-model and
> per-agent economics), written in Blood on top of @orhun's Batatui.
>
> ![demo](docs/demo.gif)
>
> Try it (Linux x86_64):
> `curl -fsSL https://www.ebbwater.net/tools/kaiusage/install.sh | sh`
> then `kaiusage doctor` to validate your connection profile.
>
> Source: https://github.com/Ebbwater/k-ai-usage
>
> Highlights: hand-drawn pulse charts, severity-sorted quota cards,
> sortable model routes with a per-route dossier, live refresh over one
> SSH connection (or a restricted forced-command key), and a Herdr pin
> integration. 48 Blood tests + PTY/CLI suites green.

## Draft: Batatui APPS.md addition

Add under "Dashboards and data":

```markdown
| [kaiusage](https://github.com/Ebbwater/k-ai-usage) | k-server AI usage dashboard: spend pulse, quota runways, model routes, agent economics. `R` refreshes live over SSH. |
```

Attach `docs/demo.gif`. Batatui's `CONTRIBUTING.md` welcomes app additions;
open the PR against `orhun/batatui` from the public repo.

## Draft: short post (X / forum)

> I turned our AI-usage tracker into a Blood + Batatui TUI: quota runways,
> spend pulse charts, model economics, live SSH refresh, one-line install.
> GIF + source: https://github.com/Ebbwater/k-ai-usage

## Notes

- Blood itself takes no outside PRs, so don't pitch an `examples/` PR;
  the package + Discord + Batatui gallery route is the intended surface.
- Keep the Ebbwater mirror in sync on release (`docs/CONNECTING.md` §6).
