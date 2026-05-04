# Host Bridge

Host Bridge is a local Web UI and USB CDC agent for ESPHome display devices.

It runs on a Mac or Ubuntu/Linux host, reads local metrics and optional service integrations, then sends compact live updates to a connected ESP display over USB serial.

![Host Bridge Web UI](images/webui-dashboard.png)

## Release Status

| Component | Status |
| --- | --- |
| macOS installer | Supported |
| Ubuntu installer | Supported |
| Home Assistant add-on | Not included in this release |
| Unraid plugin | Not included in this release |
| ZimaOS installer | Not included in this release |

## Telemetry And Status

Host Bridge sends the ESP display a compact stream of host telemetry and service status.

Core host data:

- CPU usage
- memory usage
- uptime
- network RX/TX throughput
- disk usage

Hardware sensors, when available:

- CPU temperature
- disk temperature
- GPU temperature and utilization
- fan sensor data where available

Workload status, when available:

- Docker containers
- virtual machines

The display uses that data for live status pages and dynamic charts, including CPU, disk, GPU, temperature, and network views when the host provides those values.

![Network telemetry on the ESP display](images/host-bridge-photo-1.jpg)

## Host-Aware Display

The public ESPHome config is host-aware. One YAML can adapt its pages and labels from the Host Bridge data it receives.

Supported display modes:

- Standalone
- Home Assistant
- Unraid
- ZimaOS

The current public installers are for Standalone mode on macOS and Ubuntu. Home Assistant, Unraid, and ZimaOS installer paths are kept out of this release until they are ready for public setup.

The display also uses dynamic page dots. The page indicator updates to match the pages available for the current host mode and enabled data sources, so navigation stays aligned as media, Pi-hole, workloads, and charts become available.

## Media

Optional media polling supports:

- Plex
- Jellyfin

When configured, the ESP display can show playback state, title, progress, and artwork.

![Plex now playing on the ESP display](images/host-bridge-photo-2.jpg)

## Pi-hole

Optional Pi-hole support includes:

- blocking status
- query/client/domain summary data
- enable blocking
- disable blocking
- restart DNS

Control actions are exposed through Host Bridge and can be triggered from the ESP display when configured.

![Pi-hole status on the ESP display](images/host-bridge-photo-3.jpg)

## Speed Profiles

The Web UI includes polling profiles:

- Standard
- Sport
- Ludicrous
- Manual

Standard, Sport, and Ludicrous apply preset polling intervals. Manual allows custom interval tuning.

## ESPHome Entities And Web Server

The ESPHome device exposes useful entities to Home Assistant, including:

- display config version
- host link state
- host mode
- detected host name
- wake target
- Wi-Fi signal
- host RX age
- screen brightness
- screensaver timeout
- display sleep timeout
- host CPU, memory, uptime, disk, GPU, network, Docker, and VM summary sensors where available

The screensaver and display sleep timers can be adjusted from Home Assistant or from the ESP device web server.

The ESP web server exposes device settings, diagnostics, and Host Bridge controls such as requesting a host refresh or waking the host when a wake target is configured.

The Wake Host button uses Wake-on-LAN. It is shown when a wake target MAC address is configured, and it sends a magic packet to that target from the Host Bridge machine.

## Requirements

Host Bridge:

- macOS or Ubuntu/Linux
- Python 3.9+ with `venv` support
- a USB serial connection to the ESP display

On macOS, use a full Python install from python.org or Homebrew. The system-provided Python on a fresh Mac may not include `venv`, which is required by the installer.

ESPHome display:

- Waveshare ESP32-S3 Touch AMOLED 1.64 display module
- ESPHome `2026.2.0` for the tested release path
- local `Esphome/secrets.yaml` based on `Esphome/secrets.example.yaml`

## ESPHome Version

This release is tested with ESPHome `2026.2.0`.

Newer ESPHome versions may require LVGL/display updates. Recent ESPHome builds changed display rotation handling and LVGL lambda behavior, and may cause compile errors or display artifacts until the YAML is updated.

For this release, use the tested ESPHome version when flashing `Esphome/host-key.yaml`.

## ESPHome YAML

The public display YAML is:

```text
Esphome/host-key.yaml
```

Keep the `Esphome/` folder together when flashing. It contains the YAML and required font/theme support files.

Create your own `Esphome/secrets.yaml` from `Esphome/secrets.example.yaml` before compiling or flashing. Do not commit real Wi-Fi or API secrets.

More detail is in [Esphome/README.md](Esphome/README.md).

## Ubuntu Install

Install from the public repository:

```bash
curl -fsSL https://raw.githubusercontent.com/rog713/ESP-Host-Bridge/main/install-ubuntu.sh | sudo bash
```

Rerunning the installer upgrades the files in place and restarts the service if it is already running.

Service control:

```bash
sudo systemctl status esp-host-bridge.service
sudo systemctl restart esp-host-bridge.service
sudo systemctl stop esp-host-bridge.service
sudo systemctl start esp-host-bridge.service
```

The Ubuntu installer:

- installs Host Bridge into `/opt/esp-host-bridge`
- creates a Python virtual environment
- stores config in `/opt/esp-host-bridge/data/config.json`
- installs `esp-host-bridge.service`
- grants serial access through the `dialout` group when available

After group changes, the service user may need a restart or re-login before USB serial permissions are fully active.

## macOS Install

Install from the public repository:

```bash
curl -fsSL https://raw.githubusercontent.com/rog713/ESP-Host-Bridge/main/install-mac.sh | bash
```

The macOS installer:

- installs into `~/Applications/esp-host-bridge`
- creates a Python virtual environment
- stores config in `~/Library/Application Support/ESP Host Bridge/config.json`
- installs a user LaunchAgent unless `ESP_HOST_BRIDGE_ENABLE_LAUNCH_AGENT=0`

The macOS config folder keeps the original `ESP Host Bridge` name for compatibility with existing installs.

Optional Homebrew tools can be installed during bootstrap:

```bash
curl -fsSL https://raw.githubusercontent.com/rog713/ESP-Host-Bridge/main/install-mac.sh | \
  ESP_HOST_BRIDGE_INSTALL_BREW_TOOLS=1 bash
```

LaunchAgent control:

```bash
launchctl list | rg com.rog713.esp-host-bridge
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.rog713.esp-host-bridge.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.rog713.esp-host-bridge.plist
```

Manual foreground run without the LaunchAgent:

```bash
~/Applications/esp-host-bridge/.venv/bin/esp-host-bridge webui
```

## Basic Use

1. Open `http://127.0.0.1:8654`.
2. Select the serial port for the ESP device.
3. Configure integrations as needed.
4. Save and start the agent.
5. Confirm the display shows live host data.

## Hardware And Enclosure

This project is designed around a compact ESP display companion for mini PCs and homelab hosts.

![Pi-Key enclosure](images/pi-key-enclosure-photo.jpg)

Download the enclosure model on MakerWorld: [Pi-Key](https://makerworld.com/en/models/2575571-pi-key#profileId-2840040)

NUC 14 variants to follow.

![Unifi AI-Key Inspired Enclosure for Mini-PCs](images/infinity-key-rpi5-enclosure.png)

![Pi-Key Internal View](images/pi-key-internal-view.png)

![Pi-Key Rear View](images/pi-key-rear-view.png)

More model variants are planned.

## Notes

- The configuration file is created automatically on first run.
- The Web UI is the main way to manage settings.
- If direct Web UI protection is enabled and the password is lost, remove or edit the generated `config.json` and start again.
- The UI and ESPHome/LVGL display implementation are project-specific and are not UniFi firmware.
