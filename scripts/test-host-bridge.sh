#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

(cd "$ROOT/host-bridge/core" && python3 -m unittest discover -s tests)
(cd "$ROOT/host-bridge/unraid" && python3 -m unittest discover -s tests)
python3 "$ROOT/firmware/app/tests/run_host_tests.py"
node --check "$ROOT/host-bridge/core/esp_host_bridge/host_ui.js"
python3 -m compileall -q "$ROOT/host-bridge/core/esp_host_bridge" "$ROOT/host-bridge/core/tests" "$ROOT/host-bridge/unraid/tests"
"$ROOT/scripts/sync-esphome-variants.py" --check
python3 "$ROOT/scripts/export_check.py"

echo "Host Bridge checks passed."
