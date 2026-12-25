#!/bin/sh
# Keep KAIUSAGE in front of a pinned Herdr pane: if the dashboard exits
# (crash, Ctrl-C edge, helper hiccup), bring it back instead of a bare shell.
set -u

SOURCE=$0
while [ -h "$SOURCE" ]; do
  DIR=$(CDPATH= cd -- "$(dirname -- "$SOURCE")" && pwd)
  TARGET=$(readlink "$SOURCE")
  case $TARGET in
    /*) SOURCE=$TARGET ;;
    *) SOURCE=$DIR/$TARGET ;;
  esac
done
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$SOURCE")" && pwd)

if [ -n "${KAIUSAGE_HOME:-}" ]; then
  ROOT=$KAIUSAGE_HOME
else
  # integrations/herdr/<this-file> -> install root two levels up
  ROOT=$(CDPATH= cd -- "$SCRIPT_DIR/../.." && pwd)
fi
case $ROOT in
  '~/'*) ROOT=$HOME/${ROOT#'~/'} ;;
esac
export KAIUSAGE_HOME=$ROOT

while :; do
  "$ROOT/kaiusage" "$@"
  status=$?
  if [ "$status" -eq 0 ]; then
    echo "kaiusage exited (status 0) — restarting pinned pane in 1s (Ctrl-C stops the loop)"
  else
    echo "kaiusage exited (status $status) — restarting pinned pane in 2s"
    sleep 1
  fi
  sleep 1
done
