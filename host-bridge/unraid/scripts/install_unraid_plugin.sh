#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST_DIR="${ROOT_DIR}/unraid_plugin/dist"
HOST="${UNRAID_HOST:-}"
USER_NAME="${UNRAID_USER:-root}"
PASSWORD="${UNRAID_PASSWORD:-}"
REMOTE_PLUGIN_DIR="/boot/config/plugins/esp-host-bridge"
TMP_DIR="$(mktemp -d)"
SSH_OPTS=(-o StrictHostKeyChecking=no -o PreferredAuthentications=password -o PubkeyAuthentication=no -o NumberOfPasswordPrompts=1)
trap 'rm -rf "${TMP_DIR}"' EXIT

if [[ -z "${HOST}" ]]; then
  echo "Set UNRAID_HOST to the Unraid server's address." >&2
  exit 1
fi

if [[ -z "${PASSWORD}" ]]; then
  echo "Set UNRAID_PASSWORD before running this installer." >&2
  exit 1
fi

PLG_PATH="${DIST_DIR}/esp-host-bridge.plg"
PKG_PATH="${1:-}"

command -v expect >/dev/null 2>&1 || {
  echo "expect is required on this Mac for passworded Unraid deploys." >&2
  exit 1
}

run_expect() {
  local mode="$1"
  local payload="$2"
  local log_file="$3"
  EXPECT_MODE="$mode" \
  EXPECT_USER="$USER_NAME" \
  EXPECT_HOST="$HOST" \
  EXPECT_PASSWORD="$PASSWORD" \
  EXPECT_PAYLOAD="$payload" \
  python3 - <<'PY' >"$log_file"
from __future__ import annotations
import os
import pexpect
import sys

mode = os.environ["EXPECT_MODE"]
user = os.environ["EXPECT_USER"]
host = os.environ["EXPECT_HOST"]
password = os.environ["EXPECT_PASSWORD"]
payload = os.environ["EXPECT_PAYLOAD"]

if mode == "scp":
    child = pexpect.spawn("sh", ["-lc", payload], encoding="utf-8", timeout=300)
else:
    child = pexpect.spawn(
        "ssh",
        [
            "-o", "StrictHostKeyChecking=no",
            "-o", "PreferredAuthentications=password",
            "-o", "PubkeyAuthentication=no",
            "-o", "NumberOfPasswordPrompts=1",
            f"{user}@{host}",
            "sh",
            "-s",
        ],
        encoding="utf-8",
        timeout=300,
    )

child.logfile_read = sys.stdout

while True:
    idx = child.expect([r"(?i)password:", r"yes/no", pexpect.EOF, pexpect.TIMEOUT], timeout=3)
    if idx == 0:
        child.sendline(password)
    elif idx == 1:
        child.sendline("yes")
    elif idx == 2:
        break
    elif idx == 3 and mode == "ssh":
        break
    elif idx == 3:
        continue

if mode == "ssh":
    child.send(payload)
    if not payload.endswith("\n"):
        child.send("\n")
    child.sendeof()
    child.expect(pexpect.EOF, timeout=300)

child.close()
if child.exitstatus not in (0, None):
    raise SystemExit(child.exitstatus)
if child.signalstatus is not None:
    raise SystemExit(128 + int(child.signalstatus))
PY
}

echo "Building Unraid plugin..."
( cd "${ROOT_DIR}" && ./unraid_plugin/build_unraid_plugin.sh )

if [[ -z "${PKG_PATH}" ]]; then
  PKG_PATH="$(find "${DIST_DIR}" -maxdepth 1 -name 'esp-host-bridge-*.txz' -type f | sort | tail -n 1)"
fi

if [[ ! -f "${PLG_PATH}" || ! -f "${PKG_PATH}" ]]; then
  echo "Built plugin artifacts not found after build." >&2
  exit 1
fi

echo "Verifying built package..."
( cd "${ROOT_DIR}" && ./scripts/verify_unraid_package.sh "${PKG_PATH}" )

PKG_BASE="$(basename "${PKG_PATH}")"
PLG_BASE="$(basename "${PLG_PATH}")"
SCP_CMD="scp ${SSH_OPTS[*]} '${PKG_PATH}' '${PLG_PATH}' ${USER_NAME}@${HOST}:/tmp/"
run_expect "scp" "${SCP_CMD}" "${TMP_DIR}/scp.log"

read -r -d '' REMOTE_INSTALL <<EOF || true
set -e
mkdir -p "${REMOTE_PLUGIN_DIR}/packages"
cp -f "/tmp/${PKG_BASE}" "${REMOTE_PLUGIN_DIR}/packages/${PKG_BASE}"
cp -f "/tmp/${PLG_BASE}" "${REMOTE_PLUGIN_DIR}/esp-host-bridge.plg"
plugin install "${REMOTE_PLUGIN_DIR}/esp-host-bridge.plg" forced
/etc/rc.d/rc.esp_host_bridge status || true
echo "--- event dir"
ls -la /usr/local/emhttp/plugins/esp-host-bridge/event
echo "--- started"
sed -n '1,80p' /usr/local/emhttp/plugins/esp-host-bridge/event/started 2>/dev/null || true
echo "--- stopped"
sed -n '1,80p' /usr/local/emhttp/plugins/esp-host-bridge/event/stopped 2>/dev/null || true
echo "--- starting_array"
sed -n '1,80p' /usr/local/emhttp/plugins/esp-host-bridge/event/starting_array 2>/dev/null || true
echo "--- stopped_array"
sed -n '1,80p' /usr/local/emhttp/plugins/esp-host-bridge/event/stopped_array 2>/dev/null || true
EOF
run_expect "ssh" "${REMOTE_INSTALL}" "${TMP_DIR}/install.log"

read -r -d '' REMOTE_VERIFY <<'EOF' || true
set -e
for i in 1 2 3; do
  echo "=== RESTART $i ==="
  /etc/rc.d/rc.esp_host_bridge restart || true
  sleep 2
  /etc/rc.d/rc.esp_host_bridge status || true
  tail -n 8 /var/log/esp_host_bridge_webui.log | sed 's/^/LOG: /'
  echo
done
EOF
if ! run_expect "ssh" "${REMOTE_VERIFY}" "${TMP_DIR}/verify.log"; then
  echo "Remote restart verification returned non-zero; showing captured output." >&2
fi

cat "${TMP_DIR}/scp.log"
cat "${TMP_DIR}/install.log"
cat "${TMP_DIR}/verify.log"

echo "Installed exact Unraid plugin package on ${HOST}."
