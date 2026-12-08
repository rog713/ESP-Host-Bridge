# Release Notes - 2026-04-11

## Host Bridge

- moved macOS runtime startup to the standard `esp-host-bridge` entrypoint with automatic platform bootstrap
- removed the separate `esp-host-bridge-mac` packaging path
- added page-aware polling for Docker, VMs, SABnzbd, Plex, Jellyfin, and Pi-hole
- removed the standalone Home Assistant integration surface from normal host mode
- improved Web UI setup, dashboard, and logs layout for release
- added secret reveal/hide controls with masked storage in the UI
- fixed integration command dispatch so Pi-hole controls work without enabling direct host power commands

## ESPHome

- finalized HB1 host/device transport on `host-key-dev`
- added `HOME_2` plus SABnzbd, Plex, Jellyfin, and Pi-hole pages
- added Pi-hole control pages and long-press actions
- cleaned up SAB, Jellyfin, and Pi-hole page alignment issues
- removed the temporary screenshot/debug component from the release firmware
- restored stable Plex/Jellyfin artwork loading after removing the screenshot debug stack

## Validation

- host tests: `python3 -m unittest discover -s tests`
- Python compile: `python3 -m py_compile esp_host_bridge/*.py esp_host_bridge/integrations/*.py`
- frontend syntax: `node --check esp_host_bridge/host_ui.js`
- ESPHome compile:
  - `Esphome/host-key-dev.yaml`
  - `Esphome/host-key-dev-packaged.yaml`

## Final Device Builds

- monolith:
  - `config_hash=0xb586633d`
  - `build_time_str=2026-04-11 17:31:10 -0500`
- packaged:
  - `config_hash=0xf8a18b43`
  - `build_time_str=2026-04-11 17:31:11 -0500`
