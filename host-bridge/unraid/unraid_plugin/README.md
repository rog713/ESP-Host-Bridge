# Unraid Plugin

This directory contains the Unraid plugin scaffold for the maintained `esp_host_bridge` runtime.

## What it builds

- `dist/esp-host-bridge-<version>-noarch-1.txz`
- `dist/esp-host-bridge.plg`

The generated `.plg` is self-contained and embeds the `.txz` package as base64.

## Build

Run from `host-bridge/unraid`:

```bash
unraid_plugin/build_unraid_plugin.sh
```

The build stages the runtime from `host-bridge/core` and defaults to the version declared in `host-bridge/core/pyproject.toml`.

Override the version if needed:

```bash
VERSION=5.0.0-test1 unraid_plugin/build_unraid_plugin.sh
```

The build bundles Host Bridge's Python dependencies, esptool among them (built into a wheel from source), so the
Firmware tab's recovery has esptool on Unraid.

## Release assets

GitHub release assets are now published directly from the local validated build.

Publish from `host-bridge/unraid` with:

```bash
scripts/publish_github_release.sh
```

That script validates the tree, builds once locally, pushes `main`, creates tag `v<version>` if needed, and uploads:

- `dist/esp-host-bridge.plg`
- `dist/esp-host-bridge-<version>-noarch-1.txz`

## Runtime layout on Unraid

- Runtime files:
  - `/usr/local/emhttp/plugins/esp-host-bridge/`
- Persistent state:
  - `/boot/config/plugins/esp-host-bridge/`
- Installed Python dependencies:
  - `/usr/local/emhttp/plugins/esp-host-bridge/vendor`
- Logs:
  - `/var/log/esp_host_bridge_webui.log (in RAM; gone after a reboot)`
- Service control:
  - `/etc/rc.d/rc.esp_host_bridge`

## Install on Unraid

In Unraid, go to `Plugins` -> `Install Plugin` and paste:

- `https://github.com/rog713/ESP-Host-Bridge-Unraid/releases/download/v<version>/esp-host-bridge.plg`

Then open `Tools` -> `ESP Host Bridge` and use `Open Web UI` to finish the bridge configuration. The first visit to
the web page sets its password. The web page's Firmware tab installs Host Key display releases over USB; Host Bridge
no longer builds ESPHome firmware.

## Plugin page

The Unraid page provides:

- plugin enable/disable
- service start/stop/restart
- wrapper settings for port, bind host, and autostart
- live bridge status from `/api/status`
- bridge version, telemetry freshness, ESP display state, ESP Wi-Fi state, and ESP boot state
- optional Unraid API server, services, shares, disks, and plugins detail cards when the configured key has access
- recent log tail
- link into the main ESP Host Bridge Web UI

## Notes

- The plugin packages the maintained `esp_host_bridge` package, not the older `host_metrics.py` runtime.
- Optional Unraid GraphQL API support is configured in the main Web UI, not on the wrapper page.
- The preferred local Unraid GraphQL endpoint is `http://127.0.0.1/graphql`, with automatic fallback to `http://127.0.0.1:3001/graphql`.
- Docker socket and `virsh` remain available for control commands and fallback paths when the Unraid API is disabled or unavailable.
- Disk temperature may still fall back to the local probe path if the Unraid API returns `null` for the selected disk.
- The runtime is staged from `host-bridge/core` at build time; nothing in this folder is a copy of it.
