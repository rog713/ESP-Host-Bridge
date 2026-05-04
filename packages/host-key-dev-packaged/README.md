# host-key-dev-packaged

This directory contains a split, compile-validated copy of `Esphome/host-key-dev.yaml`.
The original file remains the live editing target; this package tree proves the app can be broken into maintainable units without changing behavior.

Layout:
- `core.yaml`: board, Wi-Fi, USB CDC, fonts, display, touch, and numeric config
- `state.yaml`: globals, text sensors, online images
- `lvgl/base.yaml`: LVGL display binding
- `lvgl/pages/*.yaml`: one page per file, in original page order
- `lvgl/top-layer.yaml`: boot and host-power overlays
- `scripts/*.yaml`: behavior grouped by concern
- `intervals/*.yaml`: scheduler loops grouped by concern

Current UI notes:
- the home top-left tile is now the media entry point and opens the SAB/Plex/Jellyfin group
- Docker remains present, but it lives behind the VMS page group

The packaged root entrypoint is `Esphome/host-key-dev-packaged.yaml`.
It uses `build/host-key-packaged` so it does not collide with `host-key-dev.yaml` build output.
