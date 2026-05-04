# Host-Key ESPHome Config

This folder contains the public Host-Key ESPHome display config for Host Bridge.

## Included Files

- `host-key.yaml`: main firmware for the Waveshare ESP32-S3 Touch AMOLED 1.64 display module
- `fonts/`: required font files used by the display UI
- `packages/theme-lab/theme.yaml`: required theme definitions used by `host-key.yaml`

Keep the `Esphome/` folder together when compiling or flashing. `host-key.yaml` depends on the relative `fonts/` and `packages/` paths.

## ESPHome Version

This release was tested with ESPHome `2026.2.0`.

Newer ESPHome versions may require LVGL/display updates. Recent ESPHome builds changed display rotation handling and LVGL lambda behavior, and may cause compile errors or display artifacts until the YAML is updated.

## secrets.yaml

Create a local `secrets.yaml` file in this folder before compiling or flashing.

Start from the example:

```bash
cp Esphome/secrets.example.yaml Esphome/secrets.yaml
```

Example:

```yaml
wifi_ssid: "YOUR_WIFI_NAME"
wifi_password: "YOUR_WIFI_PASSWORD"
esp_host_bridge_api_key: "YOUR_API_KEY"
```

Do not commit your real `secrets.yaml`. It is ignored by this folder's `.gitignore`.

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

## Display Behavior

The firmware is host-aware. Host Bridge tells the display which mode is active, and the display adapts the available pages and page dots.

Supported display modes:

- Standalone
- Home Assistant
- Unraid
- ZimaOS

The screensaver timeout and display sleep timeout are exposed as ESPHome number entities. They can be changed from Home Assistant or from the ESP device web server.

The ESP web server also exposes device diagnostics and Host Bridge controls, including request host refresh and Wake Host when a wake target is configured.

## Basic Use

1. Flash `Esphome/host-key.yaml`.
2. Start Host Bridge on your Mac or Ubuntu host.
3. Open the Host Bridge Web UI.
4. Select the ESP serial port.
5. Save settings and start the agent.
6. Confirm the display shows live host data.
