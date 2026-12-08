#!/bin/bash
set -euo pipefail
curl -fsSL https://raw.githubusercontent.com/rog713/Host-Bridge/main/host-bridge/core/install-mac.sh | bash -s -- "$@"
