#!/bin/sh
# Install the restricted KAIUSAGE source-host wrapper on a tracker machine.
#
#   scripts/install-source-host.sh
#   scripts/install-source-host.sh --pubkey-file ~/.ssh/kaiusage-client.pub --install-key
#   PREFIX=/usr/local scripts/install-source-host.sh --pubkey-file client.pub
set -eu

PREFIX=${KAIUSAGE_SOURCE_PREFIX:-$HOME/.local}
PUBKEY_FILE=""
INSTALL_KEY=0
PRINT_ONLY=0

usage() {
  cat <<'EOF'
Usage: install-source-host.sh [options]
  --prefix DIR        Install wrapper under DIR/bin (default: ~/.local or $KAIUSAGE_SOURCE_PREFIX)
  --pubkey-file FILE  Client public key to authorize with a forced command
  --install-key       Append the forced-command line to ~/.ssh/authorized_keys (with backup)
  --print-only        Only print the authorized_keys line; do not install the wrapper
  -h, --help          Show this help
EOF
}

while [ $# -gt 0 ]; do
  case $1 in
    --prefix) PREFIX=$2; shift 2 ;;
    --pubkey-file) PUBKEY_FILE=$2; shift 2 ;;
    --install-key) INSTALL_KEY=1; shift ;;
    --print-only) PRINT_ONLY=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "install-source-host: unknown option: $1" >&2; exit 2 ;;
  esac
done

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
WRAPPER_SRC=$ROOT/scripts/kaiusage-source
WRAPPER_DST=$PREFIX/bin/kaiusage-source

case $PREFIX in
  '~/'*) PREFIX=$HOME/${PREFIX#'~/'} ;;
esac

if [ "$PRINT_ONLY" -eq 0 ]; then
  mkdir -p "$PREFIX/bin"
  cp "$WRAPPER_SRC" "$WRAPPER_DST"
  chmod 755 "$WRAPPER_DST"
  echo "installed: $WRAPPER_DST"
fi

if [ -n "$PUBKEY_FILE" ]; then
  pubkey=$(tr -d '\r\n' < "$PUBKEY_FILE")
  case $pubkey in
    ssh-ed25519\ *|ssh-rsa\ *|ecdsa-sha2-*|sk-ssh-ed25519*|sk-ecdsa-sha2-*) ;;
    *) echo "install-source-host: $PUBKEY_FILE does not look like an SSH public key" >&2; exit 2 ;;
  esac
  case $WRAPPER_DST in
    *'"'*|*'
'*|*' '*) echo "install-source-host: wrapper path contains characters unsafe for authorized_keys" >&2; exit 2 ;;
  esac
  line="restrict,command=\"$WRAPPER_DST\" $pubkey"
  echo "authorized_keys line:"
  printf '%s\n' "$line"
  if [ "$INSTALL_KEY" -eq 1 ]; then
    mkdir -p "$HOME/.ssh"
    chmod 700 "$HOME/.ssh"
    touch "$HOME/.ssh/authorized_keys"
    chmod 600 "$HOME/.ssh/authorized_keys"
    if grep -Fqx "$line" "$HOME/.ssh/authorized_keys"; then
      echo "already present in ~/.ssh/authorized_keys"
    else
      backup="$HOME/.ssh/authorized_keys.bak.$(date +%Y%m%d%H%M%S)"
      cp "$HOME/.ssh/authorized_keys" "$backup"
      printf '%s\n' "$line" >> "$HOME/.ssh/authorized_keys"
      echo "appended to ~/.ssh/authorized_keys (backup: $backup)"
    fi
  fi
fi

cat <<EOF

Client profile for ~/.config/kaiusage/kaiusage.env:
  KAIUSAGE_MODE=ssh
  KAIUSAGE_SSH_TARGET=kaiusage-tracker
  KAIUSAGE_REMOTE_COMMAND=kaiusage-source

Or point KAIUSAGE_REMOTE_COMMAND at the installed wrapper by absolute path.
EOF
