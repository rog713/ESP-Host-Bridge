# Host Bridge 5.1.1

- Home Assistant add-on: the manager role instead of admin, which is all it uses. Its security rating goes from 4 to 5.
  Nothing else changed; Mac, Ubuntu and Unraid installs can stay on 5.1.0.

# Host Bridge 5.1.0

- **First install** in the Firmware tab moves a display from ESPHome to Host Key firmware. Unplug the display, hold its
  BOOT button, plug it in and let go, then choose the release and click First install. Host Bridge finds the display,
  clears ESPHome's settings, writes the release and restarts it. A display that already runs Host Key firmware is
  refused and restarted. No way back to ESPHome afterwards.
- Recovery restarts the display when it writes nothing, instead of leaving it in download mode.
- The repositories are now Host-Bridge, Host-Bridge-Addon and Host-Bridge-Unraid. Old links redirect.

Works with Host Key firmware 1.0.0 and 1.1.0. Home Assistant offers 5.1.0 as an update to 5.0.0; on Unraid install the
new `.plg` from the release.

# Host Key firmware 1.1.0

- **Bezel Test** in the display's Settings: an alignment pattern for fitting the display in a housing. It has frames at
  0, 5, 10 and 15 px from the edge, ticks every 10 px, a centre crosshair and edge labels. While it shows, the screen
  stays at 80% brightness and does not dim or sleep. Tap to close it.
- Host Bridge (still 5.0.0): the dashboard no longer has the ESP Web UI tile, and the Pages tab no longer makes new
  pages (HOME pages and the info ring are unchanged). The Unraid package is root-owned, and a reinstall replaces it.

Install it from the Firmware tab: Add release with `host-key-1.1.0-65d46cb52f6b281a.zip`, then install it over USB.

# Host Bridge 5.0.0 and Host Key firmware 1.0.0

The first release of the Host Key display firmware built on ESP-IDF (5.5.4, with LVGL 9.4) instead of ESPHome, and the
Host Bridge that goes with it. Host Bridge was "V4" before this release; the firmware was 0.7.x while it was built.

## Highlights

- **One firmware image for every host.** No per-host YAML, no per-user compile, nothing home-specific built in. The
  Wake Host network is sent from the Host Bridge page instead of being compiled in.
- **Updates over USB, with rollback.** Host Bridge sends a release over the cable into the display's spare app slot,
  checked by SHA-256. A new image must confirm itself (page drawn, then 30 s, then a word from Host Bridge) or the
  bootloader goes back to the old one. About 22 s for a 1.27 MB image.
- **Recovery without buttons.** The display uses the chip's own USB-Serial-JTAG, so esptool can reset it and write
  firmware over the cable even when the firmware does not start. Host Bridge does this from its Firmware tab.
- **Crash records.** A crash leaves a core dump that Host Bridge reads over USB, saves with the version and build, and
  clears. A task watchdog restarts a hung display and leaves a record.
- **Nothing from the network on the display.** It shows only what Host Bridge reads locally and sends over USB: host
  telemetry, the Docker and VM lists, and the HOME pages. Wi-Fi is used only for Wake Host.
- **Page editor.** The web page's Pages tab arranges HOME's tiles by drag and drop, up to four HOME pages, and the
  info ring. The pages are drawn there by the display's own UI code, built to WebAssembly.

## What changed from V4

### Removed

- The ESPHome firmware builder in Host Bridge: building, network OTA, USB flashing of ESPHome images, the ESPHome
  toolchains the installers set up, and the Unraid ESPHome container. The installers no longer install ESPHome.
- On the display: its own web page, its Home Assistant API and its network OTA. Host Bridge does not republish the
  display's controls as Home Assistant entities.
- The display's "Request Host Refresh" (Host Bridge asks for the page by itself) and "Enter Bootloader Mode" (esptool
  resets the chip over the cable).
- The screensaver particle count setting (fixed at the default, 90).

### Added

- The **Firmware tab** (on every host, Home Assistant included): the display's version, build, slot, layout, last reset
  reason and Wi-Fi status; install a release over USB with automatic rollback; read and save crash records; recovery
  with esptool; display settings (brightness slider, screensaver and sleep lists, host offline and boot screen
  timeouts); the Wake Host network; Wake.
- **esptool** is now a Host Bridge dependency, for recovery.
- **HB1 version 2** between Host Bridge and a display on this firmware: the host's clock and time zone, base64 lists,
  answered commands, layouts, settings, updates and crash records. Version 1 is kept unchanged for ESPHome displays.
- The **Pages tab** with the page editor, and several HOME pages.
- A **password on the web page.** The first visit sets it (at least 8 characters); every new browser then signs in.
  It can be changed in Setup but not removed. `esp-host-bridge reset-password` clears a forgotten one. Home
  Assistant's own panel (Ingress) needs no extra password.

### Changed

- **Auto-detect opens only Espressif USB devices.** It used to open the first serial device, which on a Home Assistant
  box could be a Zigbee or Z-Wave stick.
- **The serial port is opened without resetting the display**, and the agent locks it so only one opens it.
- **The web UI restarts an agent that exits** (after 5 s, doubling up to 2 min); stopping Host Bridge stops its agent.
- Cross-site writes to the web page are refused; the config is written with mode 600, and a config that does not read
  is kept aside as `.bad-<time>`.
- The Ubuntu installer always writes the udev rule for Espressif devices and keeps ModemManager away from them.
- On Unraid the log is in `/var/log` (in RAM, not on the flash drive), and uninstalling keeps the settings.
- The Unraid plugin and the Home Assistant add-on are built from `host-bridge/core`; they no longer keep copies.

## Upgrading from V4 with an ESPHome display

**What keeps working.** Host Bridge 5.0.0 still speaks HB1 version 1 to an ESPHome display: telemetry, the Docker and
VM lists, and the display's commands work as before. The Firmware tab shows no actions for it, and recovery refuses it
(its partition table differs). Its ESPHome web page and Home Assistant entities keep working until you switch it.
Host Bridge no longer builds or updates ESPHome firmware; `esphome/` stays in the repository for displays not yet
switched.

**How to switch a display.**

1. Update Host Bridge on the host to 5.0.0 (rerun the installer, or update the Unraid plugin or Home Assistant add-on).
   Open the web page and set its password.
2. Install firmware 1.0.0 on the display by hand, once: download mode (hold BOOT while plugging in), back up the whole
   flash, then esptool writes the full archive (bootloader, partition table, ota_data_initial, app). The commands are
   in the [README](../README.md#updating-the-display).
3. Start the agent again. In the Firmware tab, set the Wake Host network and check the display settings.
4. From then on, install updates from the Firmware tab.

A display on this firmware also works with an older Host Bridge, telemetry only (version 1).

## Known limits

- Tested on one bench display: the full acceptance checklist, 20 agent restarts, cable pulls (one during an install),
  a bad image that rolled back, a crash record, and recovery from the page. Displays in daily use have not been
  switched yet.
- The first switch from ESPHome needs the BOOT button and esptool by hand (above). The display's USB name is
  Espressif's generic "USB JTAG/serial debug unit".
- Unraid: the service does not restart the web UI itself if it exits (the web UI does restart the agent). Untested
  there.
- Linux: polling disk temperature through `drivetemp` may keep a spinning disk awake. Not confirmed.
- The display does not re-initialise its touch controller after I2C errors.
- Wake Host is only on the display's HOST OFFLINE screen; the web page has no Wake Host button.
