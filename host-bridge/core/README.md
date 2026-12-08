# ESP Host Bridge

Host Bridge runs on the machine the Host Key display is plugged into. It reads the machine's telemetry (CPU,
memory, temperatures, disk, network, uptime) and its Docker containers and VMs, and sends them to the display over
USB. Its web page shows the same data, edits the display's HOME pages, and in the Firmware tab installs display
firmware over USB, reads crash records, recovers a display with esptool, and changes the display's settings and its
Wake Host network.

Nothing the display shows comes from the network: Host Bridge reads only the machine it runs on.

## Requirements

- Python 3.9 or newer
- A Host Key display on USB (Espressif USB, vendor id `303a`)
- Optional: Docker, libvirt (`virsh`), `smartctl`, and on a Mac `macmon` for CPU temperature

## Install

From a clone, in this folder:

```bash
python3 -m pip install .
```

macOS (installs into `~/Applications/esp-host-bridge`, a LaunchAgent, config in
`~/Library/Application Support/ESP Host Bridge/config.json`):

```bash
bash install-mac.sh
```

Ubuntu (a systemd service, `dialout` access and an Espressif udev rule):

```bash
sudo bash install-ubuntu.sh
```

Both installers take `ESP_HOST_BRIDGE_SOURCE_DIR` (install from a local checkout), `ESP_HOST_BRIDGE_HOST` and
`ESP_HOST_BRIDGE_PORT` (where the web page listens; default `0.0.0.0:8654`) and `ESP_HOST_BRIDGE_INSTALL_DIR`.
Rerunning an installer upgrades in place and keeps the config and the web page password.

Unraid and Home Assistant packages are built from this folder: see `../unraid` and `../home-assistant`.

## Run

```bash
esp-host-bridge webui
```

Open `http://<host>:8654`. The first visit sets the web page password; `esp-host-bridge reset-password` clears a
forgotten one. Choose the display's serial port in Setup and start the agent.

Service control:

```bash
sudo systemctl restart esp-host-bridge.service                                       # Ubuntu
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.rog713.esp-host-bridge.plist   # macOS stop
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.rog713.esp-host-bridge.plist # macOS start
```

## Displays

A display running the Host Key ESP-IDF firmware gets everything above. A display still on the old ESPHome firmware
keeps its telemetry but gets no firmware actions; switching it is described in the repository's README.

## Tests

```bash
python3 -m unittest discover -s tests
```
