# ESP Host Bridge Add-on

`esp_host_bridge/` is the Home Assistant add-on payload.

## Contents

- `config.yaml`: add-on manifest
- `app/`: the `esp_host_bridge` runtime, generated from `host-bridge/core` by `build_app.sh` (not kept in git)
- `start_addon.py`: startup wrapper
- `run.sh`: container entrypoint
- `build_app.sh`: stages `app/` from `host-bridge/core`; run it before building or publishing the add-on
