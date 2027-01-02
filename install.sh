#!/bin/sh
# KAIUSAGE installer: copies the runtime tree to a prefix, links the command,
# writes a connection profile, and optionally pins a Herdr pane / runs doctor.
set -eu

PREFIX=${KAIUSAGE_INSTALL_PREFIX:-$HOME/.local/kaiusage}
BIN_DIR=${KAIUSAGE_BIN_DIR:-$HOME/.local/bin}
CONFIG=${KAIUSAGE_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/kaiusage/kaiusage.env}
MODE=${KAIUSAGE_MODE:-ssh}
TARGET=${KAIUSAGE_SSH_TARGET:-kaiusage-tracker}
LABEL=${KAIUSAGE_SOURCE_LABEL:-ai-usage-host}
REMOTE_BIN=${KAIUSAGE_REMOTE_BIN:-aiusage}
REMOTE_COMMAND=${KAIUSAGE_REMOTE_COMMAND:-}
LOCAL_BIN=${KAIUSAGE_LOCAL_BIN:-}
HISTORY_ENABLED=${KAIUSAGE_HISTORY_ENABLED:-}
REBUILD=0
FORCE=0
FORCE_CONFIG=0
NO_LINK=0
HERDR_PIN=0
DOCTOR=1
UNINSTALL=0
PURGE_CONFIG=0
EXPLICIT_CONN=0
WIZ_ANS=""

usage() {
  cat <<'EOF'
Usage: install.sh [options]

  --prefix DIR          Install tree (default: ~/.local/kaiusage)
  --bin-dir DIR         Command link directory (default: ~/.local/bin)
  --config FILE         Profile file (default: ~/.config/kaiusage/kaiusage.env)
  --mode ssh|local|fixture|offline
                        Connection mode to write (default: ssh)
  --host TARGET         SSH alias or user@host (ssh mode)
  --label LABEL         Display label for the tracker host
  --remote-bin BIN      aiusage command/path on the tracker host (default: aiusage)
  --remote-command CMD  Restricted forced-command wrapper on the tracker host
  --local-bin BIN       Local tracker path (local mode; default: bundled scripts/local_aiusage.py)
  --repo OWNER/REPO     GitHub repo for the one-line bootstrap (default: $KAIUSAGE_REPO or Ebbwater/k-ai-usage)
  --version TAG         Release tag for the bootstrap tarball (default: $KAIUSAGE_VERSION or v2.2.2; or latest)
  --rebuild             Run make build first (requires Blood + Clang)
  --force               Replace an existing non-symlink command path
  --force-config        Overwrite an existing profile file
  --no-link             Do not link BIN_DIR/kaiusage
  --herdr-pin           After installing, pin a Herdr/hc KAIUSAGE pane
                        (uses `hc` when available, else legacy `herdr`)
  --hc-pin              Alias for --herdr-pin (prefer herdr-core/hc)
  --doctor              Run kaiusage doctor after install (default)
  --no-doctor           Skip the automatic doctor check
  --uninstall           Remove the install tree and command link
  --purge-config        With --uninstall, also remove the profile file
  -h, --help            Show this help

First run:
  With no profile and no --mode/--host/--local-bin flags, a terminal install
  runs a short wizard (local tracker / remote SSH / offline), writes the
  profile, optionally enables local history and pins an hc/herdr pane, then
  runs `kaiusage doctor`.

Examples:
  curl -fsSL https://www.ebbwater.net/tools/kaiusage/install.sh | sh
  ./install.sh --mode local --hc-pin
  ./install.sh --host user@tracker-host --label my-tracker --herdr-pin
EOF
}

die() { echo "install: $*" >&2; exit 2; }
shell_quote() {
  printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"
}

can_prompt() {
  ( : < /dev/tty ) 2>/dev/null && ( : > /dev/tty ) 2>/dev/null
}

wizard_ask() {
  _prompt=$1
  _default=$2
  WIZ_ANS=""
  printf '%s' "$_prompt" > /dev/tty
  IFS= read -r WIZ_ANS < /dev/tty || WIZ_ANS=""
  if [ -z "$WIZ_ANS" ]; then WIZ_ANS=$_default; fi
}

wizard_yesno() {
  _prompt=$1
  _default=$2
  wizard_ask "$_prompt" "$_default"
  case "$(printf '%s' "$WIZ_ANS" | tr '[:upper:]' '[:lower:]')" in
    y|yes|1) return 0 ;;
    *) return 1 ;;
  esac
}

wizard_common_options() {
  if wizard_yesno "Enable local history archive? [y/N]: " "n"; then
    HISTORY_ENABLED=1
  fi
  if command -v hc >/dev/null 2>&1 || command -v herdr >/dev/null 2>&1; then
    if wizard_yesno "Pin KAIUSAGE in a persistent pane? [Y/n]: " "y"; then
      HERDR_PIN=1
    fi
  fi
}

run_wizard() {
  _host_default=$(hostname -s 2>/dev/null || hostname 2>/dev/null || echo this-host)
  {
    printf '\nKAIUSAGE first-time setup\n'
    printf '  1) Local machine tracker (recommended: reads this machine, no SSH)\n'
    printf '  2) Remote tracker over SSH (aiusage --json on another host)\n'
    printf '  3) Offline bundled snapshot only\n'
  } > /dev/tty
  wizard_ask "Choose [1]: " "1"
  case "$WIZ_ANS" in
    2)
      MODE=ssh
      wizard_ask "SSH target (alias or user@host) [kaiusage-tracker]: " "kaiusage-tracker"
      TARGET=$WIZ_ANS
      _target_host=${TARGET##*@}
      _target_host=${_target_host%%.*}
      _target_host=${_target_host%%:*}
      wizard_ask "Display label [${_target_host:-ai-usage-host}]: " "${_target_host:-ai-usage-host}"
      LABEL=$WIZ_ANS
      wizard_common_options
      ;;
    3)
      MODE=offline
      wizard_ask "Display label [offline]: " "offline"
      LABEL=$WIZ_ANS
      ;;
    *)
      MODE=local
      wizard_ask "Display label [${_host_default}]: " "$_host_default"
      LABEL=$WIZ_ANS
      wizard_common_options
      ;;
  esac
  printf 'Setup: mode=%s label=%s\n' "$MODE" "$LABEL" > /dev/tty
}

# --- Remote bootstrap -------------------------------------------------------
# When this script is piped in (`curl ... | sh`), there is no surrounding
# checkout. Detect that, download the release tarball, and re-run the real
# installer from the extracted tree with the original arguments.
REPO=${KAIUSAGE_REPO:-Ebbwater/k-ai-usage}
RELEASE_TAG=${KAIUSAGE_VERSION:-v2.2.2}

bootstrap_from_release() {
  command -v curl >/dev/null 2>&1 || die "curl is required for the one-line install (or clone the repo and run ./install.sh)"
  _os_raw=$(uname -s)
  _arch_raw=$(uname -m)
  case $_os_raw in
    Linux) _os=linux ;;
    Darwin) _os=darwin ;;
    *) die "unsupported operating system '$_os_raw' — kaiusage ships Linux and macOS builds; on Windows use install.ps1 from the windows ZIP" ;;
  esac
  case $_arch_raw in
    x86_64|amd64) _arch=x86_64 ;;
    aarch64|arm64) _arch=arm64 ;;
    *) die "unsupported architecture '$_arch_raw' — kaiusage ships x86_64 and arm64 builds" ;;
  esac
  _libc=""
  if [ "$_os" = linux ]; then
    _libc=$(ldd --version 2>/dev/null | head -n 1)
    case $_libc in
      *musl*) _libc="-musl" ;;
      *) _libc="" ;;
    esac
  fi
  _asset="kaiusage-${RELEASE_TAG#v}-$_os-$_arch$_libc.tar.gz"
  _token=${GH_TOKEN:-${GITHUB_TOKEN:-}}
  _tmp=$(mktemp -d)
  # shellcheck disable=SC2064
  trap "rm -rf '$_tmp'" EXIT INT TERM

  _curl() {
    if [ -n "$_token" ]; then curl -fsSL -H "Authorization: Bearer $_token" "$@"; else curl -fsSL "$@"; fi
  }

  # Candidate tarball URLs, tried in order. The Ebbwater site mirror comes
  # first so the short curl URL works without any GitHub credentials; the
  # GitHub release is the fallback (and the only option for private forks).
  _candidates=""
  if [ -n "${KAIUSAGE_TARBALL_URL:-}" ]; then
    _candidates=$KAIUSAGE_TARBALL_URL
  else
    _candidates="https://www.ebbwater.net/tools/kaiusage/$_asset"
    if [ "$RELEASE_TAG" = latest ]; then
      if _curl "https://api.github.com/repos/$REPO/releases/latest" -o "$_tmp/release.json"; then
        _latest=$(grep -o "https://[^\" ]*$_asset" "$_tmp/release.json" | head -n 1)
        if [ -n "$_latest" ]; then _candidates="$_candidates $_latest"; fi
      fi
    else
      _candidates="$_candidates https://github.com/$REPO/releases/download/$RELEASE_TAG/$_asset"
    fi
  fi

  _url=""
  for _try in $_candidates; do
    echo "install: trying $_try" >&2
    if _curl "$_try" -o "$_tmp/pkg.tar.gz" 2>/dev/null; then _url=$_try; break; fi
  done
  [ -n "$_url" ] || die "could not download $_asset (tried: $_candidates)"

  if _curl "$_url.sha256" -o "$_tmp/pkg.tar.gz.sha256" 2>/dev/null; then
    _want=$(awk '{print $1}' "$_tmp/pkg.tar.gz.sha256")
    if [ -n "$_want" ]; then
      if command -v sha256sum >/dev/null 2>&1; then
        _got=$(sha256sum "$_tmp/pkg.tar.gz" | awk '{print $1}')
      elif command -v shasum >/dev/null 2>&1; then
        _got=$(shasum -a 256 "$_tmp/pkg.tar.gz" | awk '{print $1}')
      else
        die "a SHA-256 tool (sha256sum or shasum) is required to verify $_asset"
      fi
      _got=$(printf '%s' "$_got" | tr '[:upper:]' '[:lower:]')
      _want=$(printf '%s' "$_want" | tr '[:upper:]' '[:lower:]')
      [ "$_got" = "$_want" ] || die "checksum mismatch for $_asset"
      echo "install: checksum ok" >&2
    fi
  else
    die "could not download the SHA-256 sidecar for $_asset — refusing to install unverified bytes"
  fi

  mkdir -p "$_tmp/src"
  tar -xzf "$_tmp/pkg.tar.gz" -C "$_tmp/src" || die "could not extract $_asset"
  _dir=$(find "$_tmp/src" -maxdepth 1 -type d -name 'kaiusage-*' | head -n 1)
  [ -n "$_dir" ] && [ -f "$_dir/install.sh" ] || die "unexpected tarball layout in $_asset"
  KAIUSAGE_BOOTSTRAPPED=1 sh "$_dir/install.sh" "$@"
}

if [ "${KAIUSAGE_BOOTSTRAPPED:-}" != 1 ]; then
  _skip=0
  for _a in "$@"; do
    case $_a in --uninstall|-h|--help) _skip=1 ;; esac
  done
  if [ "$_skip" -eq 0 ]; then
    _src=$0
    while [ -h "$_src" ]; do
      _d=$(CDPATH= cd -- "$(dirname -- "$_src")" && pwd)
      _t=$(readlink "$_src")
      case $_t in /*) _src=$_t ;; *) _src=$_d/$_t ;; esac
    done
    _root=$(CDPATH= cd -- "$(dirname -- "$_src")" && pwd)
    if [ ! -x "$_root/bin/kaiusage" ] || [ ! -f "$_root/scripts/live_snapshot.py" ]; then
      bootstrap_from_release "$@"
      exit $?
    fi
  fi
fi

while [ $# -gt 0 ]; do
  case $1 in
    --prefix) PREFIX=$2; shift 2 ;;
    --bin-dir) BIN_DIR=$2; shift 2 ;;
    --config) CONFIG=$2; shift 2 ;;
    --mode) MODE=$2; EXPLICIT_CONN=1; shift 2 ;;
    --host|--ssh-target) TARGET=$2; EXPLICIT_CONN=1; shift 2 ;;
    --label|--source-label) LABEL=$2; EXPLICIT_CONN=1; shift 2 ;;
    --remote-bin) REMOTE_BIN=$2; EXPLICIT_CONN=1; shift 2 ;;
    --remote-command) REMOTE_COMMAND=$2; EXPLICIT_CONN=1; shift 2 ;;
    --local-bin) LOCAL_BIN=$2; EXPLICIT_CONN=1; shift 2 ;;
    --repo) REPO=$2; shift 2 ;;
    --version) RELEASE_TAG=$2; shift 2 ;;
    --rebuild) REBUILD=1; shift ;;
    --force) FORCE=1; shift ;;
    --force-config) FORCE_CONFIG=1; shift ;;
    --no-link) NO_LINK=1; shift ;;
    --herdr-pin|--hc-pin) HERDR_PIN=1; shift ;;
    --doctor) DOCTOR=1; shift ;;
    --no-doctor) DOCTOR=0; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    --purge-config) PURGE_CONFIG=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown option: $1" ;;
  esac
done

SOURCE=$0
while [ -h "$SOURCE" ]; do
  DIR=$(CDPATH= cd -- "$(dirname -- "$SOURCE")" && pwd)
  TARGET_PATH=$(readlink "$SOURCE")
  case $TARGET_PATH in
    /*) SOURCE=$TARGET_PATH ;;
    *) SOURCE=$DIR/$TARGET_PATH ;;
  esac
done
ROOT=$(CDPATH= cd -- "$(dirname -- "$SOURCE")" && pwd)

case $PREFIX in '~/'*) PREFIX=$HOME/${PREFIX#'~/'} ;; esac
case $BIN_DIR in '~/'*) BIN_DIR=$HOME/${BIN_DIR#'~/'} ;; esac
case $CONFIG in '~/'*) CONFIG=$HOME/${CONFIG#'~/'} ;; esac

LINK=$BIN_DIR/kaiusage

if [ "$UNINSTALL" -eq 1 ]; then
  if [ -L "$LINK" ]; then rm -f "$LINK"; echo "removed: $LINK"; fi
  if [ -d "$PREFIX" ]; then rm -rf "$PREFIX"; echo "removed: $PREFIX"; fi
  if [ "$PURGE_CONFIG" -eq 1 ] && [ -f "$CONFIG" ]; then rm -f "$CONFIG"; echo "removed: $CONFIG"; fi
  exit 0
fi

if [ ! -f "$CONFIG" ] && [ "$FORCE_CONFIG" -eq 0 ] && [ "$EXPLICIT_CONN" -eq 0 ] && can_prompt; then
  run_wizard
fi

case $MODE in ssh|local|fixture|offline) ;; *) die "--mode must be ssh, local, fixture, or offline" ;; esac

command -v python3 >/dev/null 2>&1 || die "python3 is required for the live helper (install Python 3.9+ and ensure python3 is on PATH)"
if [ "$REBUILD" -eq 1 ] || [ ! -x "$ROOT/bin/kaiusage" ]; then
  command -v make >/dev/null 2>&1 || die "make is required to build; install GNU Make or use a tree with bin/kaiusage"
  (cd "$ROOT" && make build)
fi
[ -x "$ROOT/bin/kaiusage" ] || die "built binary missing at $ROOT/bin/kaiusage (run ./install.sh --rebuild)"
[ -f "$ROOT/scripts/live_snapshot.py" ] || die "runtime helper missing at $ROOT/scripts/live_snapshot.py"

mkdir -p "$PREFIX/bin" "$PREFIX/scripts" "$PREFIX/integrations/herdr" "$PREFIX/config" "$PREFIX/data" "$(dirname "$CONFIG")"
# Atomic binary replace: a running hc/KAIUSAGE terminal can keep its old inode,
# while the next launch picks up the new release instead of hitting ETXTBSY.
cp "$ROOT/bin/kaiusage" "$PREFIX/bin/.kaiusage.new.$$"
mv -f "$PREFIX/bin/.kaiusage.new.$$" "$PREFIX/bin/kaiusage"
cp "$ROOT/kaiusage" "$PREFIX/kaiusage"
cp "$ROOT/scripts/live_snapshot.py" "$PREFIX/scripts/live_snapshot.py"
cp "$ROOT/scripts/local_aiusage.py" "$PREFIX/scripts/local_aiusage.py"
cp "$ROOT/scripts/fit_prices.py" "$PREFIX/scripts/fit_prices.py"
cp "$ROOT/scripts/portable.py" "$PREFIX/scripts/portable.py"
cp "$ROOT/scripts/prices.json" "$PREFIX/scripts/prices.json"
cp "$ROOT/scripts/kaiusage-source" "$PREFIX/scripts/kaiusage-source"
cp "$ROOT/scripts/install-source-host.sh" "$PREFIX/scripts/install-source-host.sh"
cp "$ROOT/config/kaiusage.env.example" "$PREFIX/config/kaiusage.env.example"
cp "$ROOT/data/"*.json "$PREFIX/data/"
cp "$ROOT/integrations/herdr/ensure_pane.py" "$PREFIX/integrations/herdr/ensure_pane.py"
cp "$ROOT/integrations/herdr/ensure_hc_pane.py" "$PREFIX/integrations/herdr/ensure_hc_pane.py"
cp "$ROOT/integrations/herdr/herdr-plugin.toml" "$PREFIX/integrations/herdr/herdr-plugin.toml"
cp "$ROOT/integrations/herdr/run-kaiusage.sh" "$PREFIX/integrations/herdr/run-kaiusage.sh"
cp "$ROOT/docs/CONNECTING.md" "$PREFIX/CONNECTING.md" 2>/dev/null || true
cp "$ROOT/README.md" "$PREFIX/README.md" 2>/dev/null || true
chmod +x "$PREFIX/kaiusage" "$PREFIX/bin/kaiusage" "$PREFIX/scripts/live_snapshot.py" \
  "$PREFIX/scripts/local_aiusage.py" "$PREFIX/scripts/fit_prices.py" "$PREFIX/scripts/portable.py" \
  "$PREFIX/scripts/kaiusage-source" "$PREFIX/scripts/install-source-host.sh" \
  "$PREFIX/integrations/herdr/ensure_pane.py" "$PREFIX/integrations/herdr/ensure_hc_pane.py" "$PREFIX/integrations/herdr/run-kaiusage.sh"

if [ -e "$CONFIG" ] && [ "$FORCE_CONFIG" -eq 0 ]; then
  echo "profile kept: $CONFIG"
else
  {
    printf '# KAIUSAGE connection profile (written by install.sh)\n'
    printf 'KAIUSAGE_MODE=%s\n' "$(shell_quote "$MODE")"
    printf 'KAIUSAGE_SOURCE_LABEL=%s\n' "$(shell_quote "$LABEL")"
    if [ "$MODE" = ssh ]; then
      printf 'KAIUSAGE_SSH_TARGET=%s\n' "$(shell_quote "$TARGET")"
      if [ -n "$REMOTE_COMMAND" ]; then
        printf 'KAIUSAGE_REMOTE_COMMAND=%s\n' "$(shell_quote "$REMOTE_COMMAND")"
      else
        printf 'KAIUSAGE_REMOTE_BIN=%s\n' "$(shell_quote "$REMOTE_BIN")"
      fi
    elif [ "$MODE" = local ]; then
      if [ -n "$LOCAL_BIN" ]; then
        printf 'KAIUSAGE_LOCAL_BIN=%s\n' "$(shell_quote "$LOCAL_BIN")"
      else
        printf 'KAIUSAGE_LOCAL_BIN=%s\n' "$(shell_quote "$PREFIX/scripts/local_aiusage.py")"
      fi
    elif [ "$MODE" = fixture ]; then
      printf 'KAIUSAGE_FIXTURE_DIR=%s\n' "$(shell_quote "$PREFIX/data")"
    fi
    if [ "$HISTORY_ENABLED" = 1 ] || [ "$HISTORY_ENABLED" = true ]; then
      printf "KAIUSAGE_HISTORY_ENABLED='1'\n"
    fi
  } > "$CONFIG"
  chmod 600 "$CONFIG"
  echo "profile written: $CONFIG"
fi

if [ "$NO_LINK" -eq 0 ]; then
  mkdir -p "$BIN_DIR"
  if [ -e "$LINK" ] && [ ! -L "$LINK" ]; then
    if [ "$FORCE" -eq 1 ]; then
      mv "$LINK" "$LINK.bak.$(date +%Y%m%d%H%M%S)"
    else
      die "refusing to replace non-symlink $LINK (use --force to back it up and replace)"
    fi
  fi
  ln -sfn "$PREFIX/kaiusage" "$LINK"
  echo "linked: $LINK -> $PREFIX/kaiusage"
fi

echo "installed: $PREFIX"
echo "run:       $PREFIX/kaiusage"

if [ "$HERDR_PIN" -eq 1 ]; then
  if command -v hc >/dev/null 2>&1; then
    KAIUSAGE_HOME=$PREFIX python3 "$PREFIX/integrations/herdr/ensure_hc_pane.py" --verbose
  else
    KAIUSAGE_HOME=$PREFIX python3 "$PREFIX/integrations/herdr/ensure_pane.py" --focus --verbose
  fi
fi
if [ "$DOCTOR" -eq 1 ]; then
  if ! KAIUSAGE_CONFIG=$CONFIG "$PREFIX/kaiusage" doctor; then
    echo "install: doctor failed — files are installed; fix $CONFIG and rerun: kaiusage doctor" >&2
    exit 1
  fi
fi
