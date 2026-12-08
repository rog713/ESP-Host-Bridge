# ESP Host Bridge Add-on Repository

This directory is the maintained source for the Home Assistant add-on export.

## Install

1. Add the published `ESP Host Bridge` add-on repository to Home Assistant.
2. Install `ESP Host Bridge`.
3. Start the add-on.
4. Open the Web UI through Home Assistant Ingress or the direct add-on URL.
5. Open the Web UI and configure your settings there.

## What it does

- sends host telemetry to an ESP display over USB CDC
- shows Home Assistant add-ons and integrations in the Web UI
- reads local host metrics such as CPU, memory, network, and disk
- keeps configuration in the Web UI instead of the Home Assistant Configuration page

## Source Layout

- `repository.yaml`: Home Assistant repository metadata
- `esp_host_bridge/`: add-on payload
- `esp_host_bridge/app/`: the `esp_host_bridge` package used to build the add-on image, generated from `host-bridge/core` by `esp_host_bridge/build_app.sh` (run it before building or publishing; not kept in git)

## Best fit

Use this add-on when Home Assistant, the ESP device, and the host resources you want to monitor are all on the same machine.

If Home Assistant is running on a different machine than the ESP device or the monitored host, use the regular Host Bridge install instead.

## Reset direct Web UI password

Home Assistant's own panel for the add-on (Ingress) needs no extra password: Home Assistant signs you in. Opening the
add-on's port directly asks for the add-on's password, set at the first direct visit. If you forget it, open the add-on
through Home Assistant's panel, go to Setup › Authentication, set a new one and save.

## Credits

- [LordGuenni](https://github.com/LordGuenni) for packaging and Home Assistant add-on structure improvements that helped shape this add-on.
