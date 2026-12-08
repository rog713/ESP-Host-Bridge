# ESP Host Bridge for Unraid

This repository is the maintained Unraid plugin line for ESP Host Bridge.

It keeps the current `esp_host_bridge` runtime and Web UI together with a dedicated Unraid plugin scaffold so the old legacy plugin can remain untouched while the Unraid integration evolves separately.

## What it includes

The runtime is not kept here: the plugin build stages `esp_host_bridge` from `host-bridge/core` (the one source, with
its version and dependencies), so the Unraid plugin always ships the same code as every other Host Bridge.

- `unraid_plugin/`
  - Unraid plugin page templates and the launcher (`run-webui.sh` sets `ESP_HOST_BRIDGE_PLATFORM_MODE=unraid`)
  - service wrapper scripts
  - packaging script for `.plg` and `.txz` (`STAGE_ONLY_DIR=<dir>` stages the plugin tree only)
- `scripts/`
  - install, package verification and release helpers
- `tests/`
  - the plugin's own tests; `host-bridge/core/tests/test_packages.py` checks the plugin ships core unchanged

## Web UI

![ESP Host Bridge Web UI](images/webui-dashboard.png)

## Unraid plugin improvements in this repo

- packages the maintained `esp_host_bridge` package instead of the older `host_metrics.py` fork
- exposes richer Unraid page status for:
  - bridge version
  - telemetry freshness
  - ESP serial / boot / display / Wi-Fi state
  - recent log tail
- adds optional Unraid 7.2+ GraphQL API support for:
  - system information
  - array state and capacity
  - Docker container inventory
  - VM inventory
  - CPU utilization
  - memory utilization
  - disk temperature
- keeps Docker socket and `virsh` available as fallback and control-command paths

## Build the Unraid plugin

Run from the repo root:

```bash
unraid_plugin/build_unraid_plugin.sh
```

Artifacts are written to:

- `unraid_plugin/dist/esp-host-bridge-<version>-noarch-1.txz`
- `unraid_plugin/dist/esp-host-bridge.plg`

The plugin build reads its version from `host-bridge/core/pyproject.toml` by default.

Override the version if needed:

```bash
VERSION=2026.03.31.5 unraid_plugin/build_unraid_plugin.sh
```

## Install the exact built package on Unraid

For passworded local installs where the remote host keeps reusing a stale same-version package, use the dedicated installer script instead of the Unraid UI:

```bash
UNRAID_HOST=<server address> UNRAID_PASSWORD='your-password' scripts/install_unraid_plugin.sh
```

`UNRAID_USER` defaults to `root`.

This script:

- rebuilds the plugin
- verifies the built `.txz`
- copies the exact `.txz` and `.plg` to the host
- forces reinstall from those exact files
- verifies the event hooks on the host
- restarts the service multiple times to catch flaky startup

## Publish a GitHub release

Release publishing now happens through the local `gh` CLI script so the exact built `.plg` and `.txz` are uploaded immediately after validation.

Publish flow:

1. bump `host-bridge/core/pyproject.toml` (or set `VERSION`)
2. commit the release changes
3. run:

```bash
scripts/publish_github_release.sh
```

The script:

- refuses to reuse an existing tag or release
- runs the local test floor
- rebuilds the plugin once locally
- pushes `main`
- creates tag `v<version>` if needed
- creates the GitHub release and uploads:

- `esp-host-bridge.plg`
- `esp-host-bridge-<version>-noarch-1.txz`

## Keep the plugin in sync

There is nothing to sync: every build stages the runtime from `host-bridge/core`. The version is core's
`pyproject.toml` version unless `VERSION` is set.

Validation commands (from `host-bridge/unraid`):

```bash
(cd ../core && python3 -m unittest discover -s tests -q)
python3 -m unittest discover -s tests -q
node --check ../core/esp_host_bridge/host_ui.js
unraid_plugin/build_unraid_plugin.sh
scripts/verify_unraid_package.sh
```

## Runtime configuration on Unraid

The Unraid plugin installs files under:

- runtime files:
  - `/usr/local/emhttp/plugins/esp-host-bridge/`
- persistent state:
  - `/boot/config/plugins/esp-host-bridge/`
- logs:
  - `/var/log/esp_host_bridge_webui.log (in RAM; gone after a reboot)`
- service control:
  - `/etc/rc.d/rc.esp_host_bridge`

## Install on Unraid

In Unraid, go to `Plugins` -> `Install Plugin` and paste the release `.plg` URL:

- `https://github.com/rog713/ESP-Host-Bridge-Unraid/releases/download/<version>/esp-host-bridge.plg`

After install:

1. open the `ESP Host Bridge` page under `Tools`
2. start the service if it is not already running
3. open the main Web UI from the wrapper page
4. configure serial and, if you want the Unraid API path, add your GraphQL API key there

## Unraid API

If you enable the optional Unraid API path in the main Web UI, use a Unraid 7.2+ GraphQL API key with at least:

- `INFO:READ_ANY`
- `ARRAY:READ_ANY`
- `DOCKER:READ_ANY`
- `VMS:READ_ANY`
- `DISK:READ_ANY`

The preferred local GraphQL endpoint is:

- `http://127.0.0.1/graphql`

If that fails, the bridge automatically falls back to:

- `http://127.0.0.1:3001/graphql`

With broader API access, the Unraid plugin page can also surface optional server, services, shares, disks, and plugins details.

## Troubleshooting

- If the Unraid API shows unavailable, start with:
  - `http://127.0.0.1/graphql`
- If you do not see optional details on the wrapper page, the API key is usually missing one or more read permissions.
- Disk temperature can still come from the local probe path if the Unraid API returns `null` for the selected disk.
- Network throughput and disk I/O still come from local host probes, not the Unraid API.

## Notes

- This repo is the new Unraid-focused plugin line.
- The older Unraid plugin scaffold in the other workspace was left intact.
- The main Web UI remains the source of truth for telemetry and bridge configuration.
