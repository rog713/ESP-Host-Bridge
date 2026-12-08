# Host Key and Host Bridge

**Host Key** is a front-panel status display for mini PCs and home servers: live system metrics, containers and VMs
on a 1.64" AMOLED touch screen.
**Host Bridge** runs on the host, collects those metrics locally and streams them to the display over USB. Its web
page handles setup, page layout and firmware updates.

![Three Host Key displays in a rack](images/pi-key-enclosure-photo.jpg)

The current release is **Host Bridge 5.0.0** and **Host Key firmware 1.1.0**, built on ESP-IDF instead of ESPHome.
See [docs/RELEASE_NOTES.md](docs/RELEASE_NOTES.md) for what changed.

## Why ESP-IDF

The display used to run ESPHome. Moving to Espressif's own ESP-IDF fixed the things ESPHome made hard:

- **One firmware for every display.** No YAML to edit and nothing to compile for your own host. The Wi-Fi network for
  Wake is set from the web page.
- **No more breakage from ESPHome updates.** New ESPHome versions kept changing how the screen and LVGL work, and the
  display had to stay on one tested version.
- **Safe updates over the USB cable.** If a new firmware does not start, the display goes back to the old one by itself.
- **Recovery without the BOOT button.** Host Bridge can rewrite a display whose firmware does not start, over the cable.
- **Crash records.** If the display crashes, Host Bridge saves what happened so it can be fixed.
- **Nothing exposed on the network.** The display has no web page or API of its own. It only shows what Host Bridge
  sends over USB.
- **The page editor.** The web page draws the display's pages with the display's own code, so what you arrange is
  exactly what it shows.

## What you need

- **The display:** a Waveshare [ESP32-S3 Touch AMOLED 1.64](https://www.waveshare.com/esp32-s3-touch-amoled-1.64.htm)
  module.
- **A USB-C data cable** from the display to the host. A charge-only cable will not work.
- **A host:** a Mac, Ubuntu or other Linux machine, an Unraid server or Home Assistant.
- **An enclosure (optional):** the Pi-Key case, below. Its parts list is on the
  [MakerWorld page](https://makerworld.com/en/models/2575571-pi-key#profileId-2840040).

## What the display shows

| | | |
|:-:|:-:|:-:|
| ![HOME](images/page-home.png) | ![Overview](images/page-layout_overview.png) | ![Network](images/page-info_network.png) |
| HOME: tap a tile to open it | Overview of the host | Network traffic, live |
| ![Docker](images/page-docker.png) | ![VMs](images/page-vms.png) | ![Host offline](images/page-host_offline.png) |
| Docker containers: start, stop, restart | Virtual machines | Host offline: wake it from the display |

- **Host telemetry:** CPU, memory, temperatures, network, disk and uptime.
- **Docker containers and VMs:** lists, with start, stop and restart from the display.
- **HOME pages:** up to four, arranged by drag and drop in the web page's Pages tab.
- **Wake the host:** when the host is off, tap Wake on the display.
- **Display updates** from the Host Bridge web page.

![The Host Bridge web page](images/webui-dashboard.webp)

## Install Host Bridge

Host Bridge needs Python 3.9 or newer (on a Mac, from python.org or Homebrew). The web page is on port 8654. The first
visit sets a password, and every new browser signs in.

**Mac**

```bash
curl -fsSL https://raw.githubusercontent.com/rog713/ESP-Host-Bridge/main/host-bridge/core/install-mac.sh | bash
```

**Ubuntu**

```bash
curl -fsSL https://raw.githubusercontent.com/rog713/ESP-Host-Bridge/main/host-bridge/core/install-ubuntu.sh | sudo bash
```

**Unraid:** Plugins › Install Plugin, with the `.plg` link from the
[Unraid releases](https://github.com/rog713/ESP-Host-Bridge-Unraid/releases).

**Home Assistant:** add the repository `https://github.com/rog713/ESP-Host-Bridge-Addon` and install ESP Host Bridge.

Then open `http://<host>:8654`, set the password, pick the display's serial port in Setup (or leave it blank to find it
by itself) and start the agent. Installer options and service commands: [host-bridge/core/README.md](host-bridge/core/README.md).

## Enclosure

The Pi-Key enclosure holds a Raspberry Pi 5 with the display in its front panel. It is a different, older design and
will no longer be updated. Download it on MakerWorld: [Pi-Key](https://makerworld.com/en/models/2575571-pi-key#profileId-2840040).

![Pi-Key enclosure](images/infinity-key-rpi5-enclosure.png)

| | |
|:-:|:-:|
| ![Inside](images/pi-key-internal-view.png) | ![Rear](images/pi-key-rear-view.png) |
| Inside | Rear |

### NUC 14/15 Pro and NUC 14 Essential (coming soon)

Enclosures for the NUC 14/15 Pro and the NUC 14 Essential, each with the display and two USB-C ports in the front
panel. They will be on MakerWorld soon. In the open photos the NUC 14 Essential is on the left and the NUC 14/15 Pro on the
right.

![NUC 14/15 Pro and NUC 14 Essential enclosures](images/nuc14-enclosure.jpg)

| | | |
|:-:|:-:|:-:|
| ![Stacked](images/nuc14-stacked.jpg) | ![Front, open](images/nuc14-front-open.jpg) | ![Rear, open](images/nuc14-rear-open.jpg) |

## Updating the display

<img src="images/page-updating.png" width="300" align="right" alt="The display while it updates">

Open the **Firmware** tab in the Host Bridge web page, add the release zip (from
[Releases](https://github.com/rog713/ESP-Host-Bridge/releases)) and install it. The display updates over the USB cable
and goes back to its old firmware by itself if the new one does not start.

The same tab sets the display's brightness, screensaver and sleep times, and the Wi-Fi network it uses to wake the host.

<br clear="right">

<details>
<summary>First install on a display still running ESPHome</summary>

A display still on ESPHome cannot be reset over USB by esptool, so the first install is done by hand. After that, every
update goes through the Firmware tab.

You need a release zip. It holds `SHA256SUMS`, `bootloader.bin`, `partition-table.bin`, `ota_data_initial.bin` and
`host_key.bin`. You also need esptool 4.x. It is installed with Host Bridge on a Mac or Ubuntu
(`<install dir>/.venv/bin/python3 -m esptool`), or use `pip install "esptool>=4.10,<5"`. Below, `esptool` stands for
that command and `PORT` for the display's port.

1. Unzip the release and check it: `shasum -a 256 -c --ignore-missing SHA256SUMS` (or `sha256sum` on Linux).
2. Stop the agent in the Host Bridge page, so the port is free.
3. Unplug the display. Hold its BOOT button, plug it in, then let go. It now shows up as Espressif's
   "USB JTAG/serial debug unit" (`/dev/cu.usbmodem…` on a Mac, `/dev/ttyACM…` on Linux).
4. Back up the whole flash. This file is the only way back to the ESPHome firmware:

   ```bash
   esptool --chip esp32s3 --port PORT --after no_reset read_flash 0 0x1000000 host-key-esphome-backup.bin
   ```

5. Clear the settings and crash-record areas (they hold leftovers of ESPHome's layout), then write the release:

   ```bash
   esptool --chip esp32s3 --port PORT --after no_reset erase_region 0xc000 0x14000
   esptool --chip esp32s3 --port PORT --after no_reset erase_region 0xe20000 0x40000
   esptool --chip esp32s3 --port PORT --after watchdog_reset write_flash \
     0x0 bootloader.bin 0x8000 partition-table.bin 0x9000 ota_data_initial.bin 0x20000 host_key.bin
   ```

6. The display restarts on the new firmware. Start the agent again. The Firmware tab now shows its version.
7. In the Firmware tab, set the Wake Host network (it used to be built into the ESPHome image).

To go back to ESPHome, put the display in download mode again and write the backup: `write_flash 0 host-key-esphome-backup.bin`.

</details>
