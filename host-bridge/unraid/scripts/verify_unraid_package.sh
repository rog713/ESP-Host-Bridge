#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CORE_DIR="$(cd "${ROOT_DIR}/../core" && pwd)"
DIST_DIR="${ROOT_DIR}/unraid_plugin/dist"
PKG_PATH="${1:-$(find "${DIST_DIR}" -maxdepth 1 -name 'esp-host-bridge-*.txz' -type f | sort | tail -n 1)}"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_DIR}"' EXIT

if [[ -z "${PKG_PATH}" || ! -f "${PKG_PATH}" ]]; then
  echo "Package not found. Build the Unraid plugin first." >&2
  exit 1
fi

tar -xf "${PKG_PATH}" -C "${TMP_DIR}"

APP_DIR="${TMP_DIR}/usr/local/emhttp/plugins/esp-host-bridge/app/esp_host_bridge"
PAGE_FILE="${TMP_DIR}/usr/local/emhttp/plugins/esp-host-bridge/ESPHostBridge.page"
SERVICE_FILE="${TMP_DIR}/usr/local/emhttp/plugins/esp-host-bridge/php/service.php"
RUN_WEBUI_FILE="${TMP_DIR}/usr/local/emhttp/plugins/esp-host-bridge/scripts/run-webui.sh"
EVENT_DIR="${TMP_DIR}/usr/local/emhttp/plugins/esp-host-bridge/event"

failures=0

pass() {
  printf 'PASS: %s\n' "$1"
}

fail() {
  printf 'FAIL: %s\n' "$1" >&2
  failures=$((failures + 1))
}

require_pattern() {
  local file="$1"
  local pattern="$2"
  local label="$3"
  if grep -Fq -- "$pattern" "$file"; then
    pass "$label"
  else
    fail "$label ($file missing: $pattern)"
  fi
}

require_match() {
  local src="$1"
  local built="$2"
  local label="$3"
  if cmp -s "$src" "$built"; then
    pass "$label"
  else
    fail "$label ($(basename "$built") does not match source tree)"
  fi
}

require_absent() {
  local path="$1"
  local label="$2"
  if [[ ! -e "$path" ]]; then
    pass "$label"
  else
    fail "$label (unexpected path present: $path)"
  fi
}

echo "Verifying built Unraid package: ${PKG_PATH}"

require_pattern "${APP_DIR}/webui_app.py" "platform-mode" "built app contains platform mode UI"
require_pattern "${APP_DIR}/runtime.py" "state.hb1_proto_seen = False" "built runtime resets HB1 negotiation on reconnect"
require_pattern "${APP_DIR}/runtime.py" "\"platform_mode\": current_host().platform" "built runtime reports the host platform"
require_pattern "${APP_DIR}/integrations/workload_status.py" "unraid_graphql" "built Docker and VM status support the Unraid GraphQL source"
require_pattern "${APP_DIR}/integrations/unraid.py" "unraid_graphql" "built Unraid integration reads GraphQL"
require_pattern "${PAGE_FILE}" "Mode:" "built wrapper page exposes platform mode pill"
require_pattern "${SERVICE_FILE}" "hm_unraid_graphql_snapshot" "built wrapper service includes Unraid GraphQL snapshot path"
require_pattern "${RUN_WEBUI_FILE}" "ESP_HOST_BRIDGE_PLATFORM_MODE=\"unraid\"" "built wrapper exports unraid platform mode"
require_pattern "${EVENT_DIR}/started" "/etc/rc.d/rc.esp_host_bridge start" "built started hook starts the service"
require_pattern "${EVENT_DIR}/stopped" "/etc/rc.d/rc.esp_host_bridge stop" "built stopped hook stops the service"
require_pattern "${EVENT_DIR}/starting_array" "/etc/rc.d/rc.esp_host_bridge start" "built starting_array hook starts the service"
require_pattern "${EVENT_DIR}/stopped_array" "/etc/rc.d/rc.esp_host_bridge stop" "built stopped_array hook stops the service"

if find "${TMP_DIR}" -name '._*' -print -quit | grep -q .; then
  fail "package contains macOS AppleDouble metadata files"
else
  pass "package contains no macOS AppleDouble metadata files"
fi

require_match "${CORE_DIR}/esp_host_bridge/webui_app.py" "${APP_DIR}/webui_app.py" "packaged webui_app.py matches host-bridge/core"
require_match "${CORE_DIR}/esp_host_bridge/runtime.py" "${APP_DIR}/runtime.py" "packaged runtime.py matches host-bridge/core"
require_match "${CORE_DIR}/esp_host_bridge/host_ui.js" "${APP_DIR}/host_ui.js" "packaged host_ui.js matches host-bridge/core"
require_match "${CORE_DIR}/esp_host_bridge/host_ui.css" "${APP_DIR}/host_ui.css" "packaged host_ui.css matches host-bridge/core"
require_match "${CORE_DIR}/esp_host_bridge/integrations/docker.py" "${APP_DIR}/integrations/docker.py" "packaged docker integration matches host-bridge/core"
require_match "${CORE_DIR}/esp_host_bridge/integrations/vms.py" "${APP_DIR}/integrations/vms.py" "packaged VM integration matches host-bridge/core"
require_absent "${APP_DIR}/zimaos_api.py" "packaged V3 runtime does not include removed ZimaOS API"
require_match "${CORE_DIR}/esp_host_bridge/unraid_api.py" "${APP_DIR}/unraid_api.py" "packaged unraid_api.py matches host-bridge/core"
require_match "${ROOT_DIR}/unraid_plugin/templates/esp-host-bridge.page" "${PAGE_FILE}" "packaged wrapper page matches private Unraid template"
require_match "${ROOT_DIR}/unraid_plugin/templates/service.php" "${SERVICE_FILE}" "packaged wrapper service matches private Unraid template"
require_match "${ROOT_DIR}/unraid_plugin/templates/run-webui.sh" "${RUN_WEBUI_FILE}" "packaged run-webui.sh matches private Unraid template"

if [[ "$failures" -ne 0 ]]; then
  printf '\nUnraid package verification failed with %d issue(s).\n' "$failures" >&2
  exit 1
fi

echo "Unraid package verification passed."
