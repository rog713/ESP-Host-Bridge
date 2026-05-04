# ESPHome Files

This folder contains the public Host-Key ESPHome display config for Host Bridge.

## Included Files

- `host-key.yaml`  
  Main Host-Key firmware for the Waveshare ESP32-S3 Touch AMOLED 1.64 display module.

- `fonts/`  
  Required font files used by the display UI.

- `packages/theme-lab/theme.yaml`  
  Required theme definitions used by `host-key.yaml`.

Keep the `Esphome/` folder together when compiling or flashing. Do not move `host-key.yaml` by itself unless you also preserve the same relative `fonts/` and `packages/` paths.

## ESPHome Version

This release was tested with ESPHome `2026.2.0`.

Newer ESPHome versions may require LVGL/display updates. Recent ESPHome builds changed display rotation handling and LVGL lambda behavior, and may cause compile errors or display artifacts until the YAML is updated.

## secrets.yaml

Create a local `secrets.yaml` file in this `Esphome/` folder before compiling or flashing.

Example:

```yaml
wifi_ssid: "YOUR_WIFI_NAME"
wifi_password: "YOUR_WIFI_PASSWORD"
esp_host_bridge_api_key: "YOUR_API_KEY"
```

Do not commit your real `secrets.yaml`.

If placeholder values are left in `secrets.yaml`, Wi-Fi and API connections will fail after flashing.

## Validate

From the repository root:

```bash
esphome config Esphome/host-key.yaml
```

## Flash Over OTA

```bash
esphome run Esphome/host-key.yaml --device <device-ip>
```

## Flash Over USB

These configs use USB CDC for normal Host Bridge communication. If USB flashing does not connect while the device is running normally, put the ESP32-S3 into boot/download mode first, then run:

```bash
esphome run Esphome/host-key.yaml --device <serial-port>
```

Example serial ports:

```text
/dev/cu.usbmodemXXXX
/dev/ttyACM0
```

## Basic Use

1. Flash `Esphome/host-key.yaml`.
2. Start Host Bridge on your Mac or Ubuntu host.
3. Open the Host Bridge Web UI.
4. Select the ESP serial port.
5. Save settings and start the agent.
6. Confirm the display shows live host data.

## Display Behavior

The firmware is host-aware. Host Bridge tells the display which mode is active, and the display adapts the available pages and page dots.

Supported display modes:

- Standalone
- Home Assistant
- Unraid
- ZimaOS

This first public release includes the standalone Mac and Ubuntu Host Bridge installers. Home Assistant, Unraid, and ZimaOS installer paths are planned for a later public release.
