# ESP Host Bridge

ESP Host Bridge runs the Host Bridge Web UI inside Home Assistant for an ESP display connected over USB.

## Best fit

Use this add-on when Home Assistant, the ESP device, and the host resources you want to monitor are all on the same machine.

## How it works

- runtime settings are stored in `/data/config.json`
- settings are managed in the Web UI
- the Web UI is available through Home Assistant Ingress
- opening the add-on's port directly asks for a password, set at the first direct visit
- the add-on vendors the maintained `esp_host_bridge` package into `/opt/esp-host-bridge/app`

## The display

Host Bridge 5.x is made for Host Key display firmware 1.x, which talks to Host Bridge only over USB. The Firmware tab
installs display releases over USB (with automatic rollback), reads crash records, and holds the display's settings and
its Wake Host network. A display still on ESPHome keeps its telemetry; its First install card moves it to Host Key
firmware. The add-on does not build ESPHome firmware.

## Data sources

- local host telemetry for CPU, memory, uptime, network, disk, and sensors when available
- Home Assistant Supervisor API for add-ons and host power control
- Home Assistant Core WebSocket API for integrations

## Reset direct Web UI password

Home Assistant's own panel for the add-on (Ingress) needs no extra password. If you forget the password for direct
access, open the add-on through Home Assistant's panel, go to Setup › Authentication, enter a new password and save.
The password can be changed but not turned off.
