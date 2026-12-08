#!/bin/sh
# Stages the Host Bridge runtime into the add-on's Docker context (app/) from host-bridge/core, the one source.
# Run before building or publishing the add-on; app/ is generated and not kept in git.
#   ./build_app.sh            # into app/ beside this script
#   ./build_app.sh <dir>      # into another directory (the package tests use this)
set -eu

ADDON_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
CORE_DIR=$(CDPATH= cd -- "$ADDON_DIR/../../core" && pwd)
DST_DIR="${1:-$ADDON_DIR/app}"

rm -rf "$DST_DIR"
mkdir -p "$DST_DIR"
cp "$CORE_DIR/pyproject.toml" "$DST_DIR/pyproject.toml"
cp "$CORE_DIR/README.md" "$DST_DIR/README.md"
rsync -a \
  --exclude='__pycache__/' \
  --exclude='*.pyc' \
  --exclude='config.json' \
  "$CORE_DIR/esp_host_bridge/" "$DST_DIR/esp_host_bridge/"

echo "Staged esp_host_bridge from $CORE_DIR into $DST_DIR"
