#!/bin/bash
set -euo pipefail
curl -fsSL https://raw.githubusercontent.com/rog713/ESP-Host-Bridge/main/host-bridge/core/install-ubuntu.sh | bash -s -- "$@"
