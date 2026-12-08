# HB1: the line protocol between Host Bridge and the display

Both halves run the vectors in `vectors/`: the Python tests (`host-bridge/core/tests/test_hb1_contract.py`) and the
C tests (the parser in `firmware/app/main/link/hb1.c`, compiled on the Mac by the same Python test, and from step 3 the
firmware's own host tests). A change to the protocol is a change to this file and the vectors first.

## Lines

- One frame per line, ended by `\n`. A `\r` before it is ignored. Text is UTF-8.
- A frame is `HB1|T=<TYPE>|<KEY>=<value>|...`. Keys are upper-case ASCII letters and digits; each key appears at most
  once; field order carries no meaning.
- A value runs from the first `=` after its key to the next `|`, so a value may hold `=` but never `|`. Senders turn
  `|` into `/` and CR or LF into a space, and strip spaces at both ends (`build_hb1_frame` in `runtime.py`).
- Text that must survive exactly (names, descriptions, anything with `/` in it) goes base64 (RFC 4648, with padding);
  those fields are marked *b64* below.
- A present-but-empty field (`KEY=`) means "known to be empty" or "not available"; a missing field means "no news":
  the receiver keeps what it had.
- `SEQ` (host frames) counts up by one per frame for the life of the host session; the display does not reject gaps.
- The display accepts lines up to **4096 bytes** without the newline (it says so as `RXMAX` in `DEV`) and drops a longer
  line whole. The ESPHome firmware's limit was 2048, so frames over 2048 bytes go only to a display that sent `DEV`.
- Lines that do not start with `HB1|` are legacy (`CMD=...`, `ESP=...`) or the display's log lines (they start with a
  level letter and a timestamp, for example `I (1234) link: ...`). A receiver ignores what it does not know.
- An unknown `T` is ignored, as is an unknown key: both halves can add fields without breaking the other.

## Host to display

**HELLO** (start of every rotation; the only frame sent while the display sleeps)
`SESSION` host session id, new on every agent start · `HOSTNAME` · `PWR` `RUNNING` (or a power state after a power
command) · `REQ=VIEW` while the host has not yet heard which page is on screen · `HOSTIP` when known.

**SYS** (host telemetry)
`MODE` `LINUX`, `MACOS`, `UNRAID`, `HOMEASSISTANT` or `GENERIC` (any other host; `LINUX` and `MACOS` added 4 Dec 2026,
older Host Bridges send `GENERIC` for both; a display treats a value it does not know as `GENERIC`) · `CPU`, `MEM` percent, one decimal · `TEMP` CPU °C, one decimal ·
`TEMPAV` 1/0 · `UP` seconds · `RX`, `TX` kbit/s · `IFACE` · `WOLMAC` `AA:BB:CC:DD:EE:FF` or empty · `DISK` disk °C ·
`DISKTAV` 1/0 · `DISKPCT` percent used.

**WORK** (workloads)
`DOCKEN`, `VMSEN` 1/0 · `DOCKTXT` items `name/state` joined by `;` · `VMSTXT` items `name/state/vcpus/mem_mib/label`
joined by `;`. (These keep the ESPHome firmware's `/` separators; a name holding `/` is cut there. New fields will be b64.)

**AI** (Keystone status; only to a display whose `DEV` lists `keystone` in `CAPS`). Every field may be empty, shown
as a dash.
`ADOPT` 1/0 · `CONSOLE` *b64* console name · `PROTECT` 1/0, the Protect control link is up · `VER` Keystone version ·
`UP` seconds since the Keystone container started · `VLM` 1/0, the vision model answered its last health check ·
`VLMNAME` *b64* model name · `CAPOK`, `CAPFAIL` captions written and failed · `CAPAVG`, `CAPLAST` caption time in ms ·
`QUEUE` events waiting · `SEARCH` Find Anything searches served (text and image) · `IDX` 1/0, the search index is
ready · `PROC` *b64* which processor each model runs on, `role:provider` pairs joined by `;`.

**AICAP** (one caption; same rule as `AI`; only new event ids are sent, oldest first, so the newest arrives last)
`ID` Keystone's event id, at most 64 characters · `TS` Unix seconds · `CAM` *b64* camera name, cut to 64 characters ·
`DESC` *b64* the description, cut to 280 characters · `TAGS` *b64* tags joined by `, `, cut to 200 characters ·
`MS` caption time in ms. (Cuts are in characters, before encoding.) The longest possible frame is about 3,050 bytes.

The vectors' Keystone status has the shape of Keystone v0.1.2's `/api/status` as its source builds it (`app.py`
`get_status`, `worker.py` `status`); a live read from the server replaces it in step 7, before the integration ships.

**WAKE** (the Host Bridge page's "Wake Display"; only when `CAPS` lists `settings`): wakes the display from the
screensaver or sleep as a touch would, and restarts its idle timers. No fields.

**GET** `WHAT=DEV` or `WHAT=CFG`: asks the display to send `DEV` or `CFG` now.

**SET** (display settings; only to a display whose `CAPS` lists `settings`). Any subset of: `BRIGHT` 0-255 ·
`SSAVER` screensaver timeout s, 10-3600 · `SLEEP` display sleep timeout s, 30-7200 · `OFFLINE` host offline timeout s,
3-120 · `BOOTSCR` boot screen timeout s, 5-300 · `PARTICLES` screensaver particles, 10-500. Out-of-range values are
clamped, unparsable ones ignored. The display saves them and answers `CFG`.

**WIFI** (only when `CAPS` lists `wifi`) `SSID` *b64* · `PASS` *b64*. Wi-Fi is only for Wake Host. An empty `SSID`
forgets the network. The display saves them, reconnects and answers `CFG`; it never sends the password back.

**UPD** (firmware update into the spare slot; see below) `OP=BEGIN|SIZE=<bytes>|SHA=<64 hex>`,
`OP=DATA|OFF=<offset>|D=<b64 chunk>|CRC=<8 lowercase hex>`, `OP=END`, `OP=ABORT`. `CRC` is the CRC-32 (zlib's) of the
chunk's bytes; from firmware 0.7.3 it is required, and a chunk without it or not matching it is refused. Every chunk
but the last is exactly `CHUNK` bytes (READY's).

## Display to host

**VIEW** `PAGE` the page on screen: `HOME`, `DOCKER`, `VMS` today; the new firmware adds the others (`INFO_1`...,
`SETTINGS_1`, `AI_STATUS`, `AI_CAPTIONS`). Sent on a page change, and every 3 s while the host has not acknowledged.

**DEV** (new firmware only: who the display is; sent on the first host frame after boot, when `SESSION` changes, after an
image confirms itself, and on `GET`)
`PROTO=2` · `FW` public version · `BUILD` 16 hex digits of the image's ELF SHA-256 · `HW` board id · `SLOT` `ota_0`
or `ota_1` · `IMG` `pending`, `valid` or `flashed` · `RESET` reset reason (`POWERON`, `SW`, `PANIC`, ...) · `BOOT` 8 hex
digits, random per boot · `RXMAX` · `CAPS` comma list (`update`, `settings`, `wifi`, `screenshot`, `layout`, `homes`,
`coredump`; later `keystone`) · `LAYOUT` (see "Layouts") · `CORE` 1/0 (see "Crash records").
A display that never sends `DEV` is an ESPHome display: HB1 v1 frames only, lines up to 2048 bytes.

**CFG** (the display's settings; sent after `SET`, `WIFI`, `GET WHAT=CFG`, a change made on screen, and with the
first `DEV`) `BRIGHT`, `SSAVER`, `SLEEP`, `OFFLINE`, `BOOTSCR`, `PARTICLES` as in `SET` (the effective values, so a
sleep timeout not above the screensaver timeout reads as screensaver + 1) · `WIFI` *b64* the saved network name, empty
when none · `WIFIPW` 1/0, a password is saved.

**UPD** replies: `OP=READY|SLOT|CHUNK=<max bytes per DATA>|OFF=0[|WIN=<frames>]`, `OP=ACK|OFF=<next offset wanted>[|FOR=<the
OFF of the DATA it answers>]` (`FOR` from 0.7.4, so a host with frames in flight knows which one each answer is for),
`OP=DONE|SLOT|SHA`, `OP=ERR|CODE|OFF`, `OP=ABORTED`.

**Legacy lines, kept unchanged:** `ESP=BOOT,ID=<8 hex>,REASON=<reason>` (both firmwares, on boot until the host
answers); `CMD=display_sleep`, `CMD=display_wake`, `CMD=shutdown`, `CMD=restart`, `CMD=docker_start:<name>`,
`CMD=docker_stop:<name>`, `CMD=vm_start:<name>`, `CMD=vm_stop:<name>`, `CMD=vm_force_stop:<name>`,
`CMD=vm_restart:<name>`; `ESP=WIFI,STATE=CONNECTED,RSSI=<dBm>,IP=<ip>,SSID=<ssid>` or
`ESP=WIFI,STATE=DISCONNECTED,REASON=<n>,SSID_LEN=<n>` (both firmwares; commas, CR and LF in a value become `_`, an
empty value is `-`). The new firmware does not send `ESP=FIRMWARE`.

## Screenshots (only to a display whose `CAPS` lists `screenshot`)

The display sends a picture of exactly what it last drew: it redraws the whole screen once into a copy taken from its
own drawing (not read back from the panel), then sends the copy in chunks, a line at a time, while the link carries on
with its other frames between them. The Host Bridge web page shows it beside its own drawing of the same page.

**SHOT** (host to display) `OP=GET`: send a screenshot now.

**SHOT** (display to host), all with `ID`, counting up from 1 per boot:
- `OP=BEGIN|ID|W=456|H=280|FMT=RGB565LE|ENC=RLE16|PAGE=<view>|LAYERS=<list>`: a picture follows. `PAGE` is the page
  under everything (the `VIEW` name); `LAYERS` lists what was drawn over it, in this order, comma separated, empty when
  nothing: `BOOT` (boot screen), `SAVER` (screensaver), `DARK` (asleep: the panel is off, the picture is what it
  would show), `OFFLINE` (the HOST OFFLINE screen), `CARD` (a Docker or VM detail card), `TOAST` (a command's answer),
  `UPDATE` (an update arriving).
- `OP=DATA|ID|Y=<first row>|N=<rows>|D=<b64>`: rows `Y` to `Y+N-1`, whole rows only, in order from row 0. `D` holds at
  most 2700 bytes before base64 (3600 after), so every line stays under 3,700 bytes.
- `OP=END|ID|CRC=<8 lowercase hex>|MS=<ms>`: `CRC` is the CRC-32 (zlib's) of the whole picture as raw pixels, row
  after row, each pixel 2 bytes little-endian; `MS` is how long the redraw took.
- `OP=ERR|ID|CODE=<code>`: no picture: `BUSY` (one is still being sent; `ID` is that one's), `MEM` (no memory for
  the copy), `DISPLAY` (the display is not drawing).

Pixels are RGB565 (`FMT=RGB565LE`: red in the top 5 bits; little-endian when counted as bytes). `ENC=RLE16` codes
each row on its own, as packets of a header byte and pixels: a header `h` below 128 is followed by `h+1` pixels as
they are (2 bytes each); a header of 128 or more is followed by one pixel that repeats `h-126` times (2 to 129).
The display codes greedily: two or more equal pixels in a row are a repeat (129 at most, the rest starts the next
packet); other pixels are gathered as they are, up to 128, until a repeat starts. A receiver accepts any valid coding.

The host drops a picture whose rows do not decode to exactly `W` pixels each, arrive out of order, do not cover the
whole picture, or whose `CRC` does not match, and gives up on one when no `SHOT` line for its `ID` arrived for 5 s.
The vectors are in `vectors/shot.json`.

## The update exchange

1. Host: `BEGIN` with the image's size and SHA-256. Display: `READY` with the slot it will write and the largest chunk
   (2880 bytes, 3840 as base64). Or `ERR`: `ARGS`, `NOSLOT`, `SIZE` (bigger than the slot), `FLASH`.
2. Host: `DATA` frames in order. Each is answered with `ACK` and the next offset the display wants; a damaged, repeated
   or out-of-order frame is answered with the offset still wanted, and the host resends from there. When `READY` has
   `WIN` (step 6, 5 Dec 2026; firmware 0.7.3), the host may have up to `WIN` `DATA` frames sent and not yet answered:
   the display's USB receive buffer holds that many, and more would overflow it and splice lines together. Without
   `WIN`, one at a time. After a frame is refused, the ones already sent behind it are answered with the same offset,
   and the host goes back to that offset once and carries on. Every `DATA` carries `CRC`, so a damaged chunk is
   refused at once rather than found by the SHA-256 at `END`. The first chunk
   must be this firmware (`ERR CODE=PROJECT` otherwise). No frame for 15 s drops the transfer (`ERR CODE=TIMEOUT`).
3. Host: `END`. The display checks the SHA-256 of what arrived (`SHA`), the image itself (`IMAGE`), then reads the
   slot back from flash and hashes it again (`VERIFY`); then sets it as the boot image and answers `DONE`, and restarts
   half a second later.
4. The new image boots `pending`. It confirms itself once it has drawn to the panel, has run 30 s, and has heard a
   `HELLO` whose `DEVBOOT` is the `BOOT` of its own `DEV` (so the host has heard it: both directions of the link work,
   and the next update can arrive); then it sends `DEV` with `IMG=valid`. If it does not within 90 s of starting, or
   it resets first, it goes back to the old image, which then reports its own `BUILD` in `DEV`: the host compares
   `BUILD` before and after. (Firmware 0.7.4 on; before, any valid host frame confirmed it.) The host must stay
   connected and keep sending `HELLO` until then.

While an update is under way the host sends nothing else to the display (no `SYS`, `WORK`, `LAYOUT`, ...): the
window `WIN` leaves no room in the display's receive buffer for other lines.

Refusals besides those above: `RANGE` (a chunk past `SIZE`), `BUSY` (an update just finished and the display is
restarting), `PENDING` (the running image is not confirmed yet: it cannot take another until it is).

## Crash records (only to a display whose `CAPS` lists `coredump`; step 6, 5 Dec 2026)

When the display crashes it writes a core dump to its `coredump` partition and restarts. Host Bridge reads it over USB
and decodes it with the archived ELF of the build `DEV` reported, so a user's crash can be found without a debugger.

**CORE** (host to display): `OP=GET` (send the record), `OP=ERASE[|SHA=<64 hex>]` (forget it, once read; with
`SHA`, only if it is still the record of that SHA-256, so one written since stays: answered `ERR CODE=CHANGED`).
**CORE** (display to host):
- `OP=NONE`: no record. `OP=ERR|CODE=DAMAGED`: a record that does not check out (its own checksum).
- `OP=BEGIN|SIZE=<bytes>|SHA=<64 hex>`: a record follows; `SHA` is the SHA-256 of its bytes.
- `OP=DATA|OFF=<offset>|D=<b64>`: the record's bytes from `OFF`, in order, at most 2700 bytes a line before base64.
- `OP=END`: all sent. The host checks the size and the SHA-256.
- `OP=ERASED` after `ERASE`; `OP=ERR|CODE=<code>` (`READ`, `ERASE`, `BUSY`, `DAMAGED`, `CHANGED`, `OP`).

`DEV` gains `CORE=1` while a record is kept (`0` without), so Host Bridge knows to fetch it after a crash restart.

## Version 2 (displays that send `DEV` with `PROTO=2`; owner's decision, 4 Dec 2026)

Same framing as above. ESPHome displays never send `DEV`, so Host Bridge keeps version 1 for them unchanged (frames,
cadence and the legacy lines). Version 2 fixes what version 1 patched over: one frame a second in turn, lists with
ambiguous separators, commands with no answer, and four line formats from the display.

**Who speaks which.** Host Bridge switches a serial connection to version 2 when it receives `DEV` with `PROTO` of 2 or
more, and back to version 1 when the connection is reopened or the display sends `ESP=BOOT` until its next `DEV`. Host
Bridge says it speaks version 2 by adding `PROTO=2` to its `HELLO`. The display sends version 2 commands and status
only to a host whose last `HELLO` had `PROTO=2`; to any other host it sends the version 1 lines (`CMD=...`,
`ESP=WIFI,...`). The display understands both versions of every host frame at all times.

**HELLO, version 2 fields:** as version 1, plus `DEVBOOT=<the BOOT of the last DEV heard>` (from 0.7.4, how a new
image knows the host hears it; see "The update exchange"), `PROTO=2` and `TIME=<Unix seconds, UTC>`, the host's clock (the display
has none; it keeps the offset from its own uptime to show the times of captions and events). `TZ=<minutes east of UTC>`
gives the host's local offset for showing them in local time.

**Host to display, version 2 cadence.** `HELLO` every 5 s and at once on a change. `SYS` every second. `WORK` at once
when a list or flag changes, else every 10 s (the display calls a list stale after 30 s). `AI` and `AICAP` as before.
While the display sleeps, only `HELLO`. Polling the host never delays a frame: Host Bridge polls on its own schedule
and sends the latest values.

**SYS, version 2:** the same fields, but a value the host cannot read is sent present and empty (`CPU=`), never as
0; the display shows "--" for it at once. A source the host does not have at all (no disk temperature sensor) still
uses `TEMPAV=0` / `DISKTAV=0`. (Version 1 keeps sending 0, as the ESPHome firmware expects.)

**WORK, version 2 fields** (in place of `DOCKTXT` and `VMSTXT`; `DOCKEN` and `VMSEN` unchanged):
- `DOCK`: items joined by `;`, fields by `,`: *b64* name, running `1`/`0`, *b64* status text (for example "Up 3 days").
- `VMS`: items joined by `;`, fields by `,`: *b64* name, state key (`running`, `paused`, `shutoff`, `crashed`,
  `other`), vCPUs (empty when unknown), memory MiB (empty when unknown), *b64* state label (for example "Running").
- Names are the full names (version 1 cut them to 24 characters), and commands from the display name the same full
  name. Base64 never contains `,` or `;`, so any name survives exactly. Present but empty: no items. Missing: no news.
- Host Bridge sorts as the display shows them (Docker running first; VMs running, paused, the rest) and sends at most
  32 items per list.

**Commands with answers.** The display sends `HB1|T=CMD|ID=<n>|DO=<verb>` with `NAME=<b64>` for workload verbs. `ID`
counts up from 1 per boot. Verbs: `display_sleep`, `display_wake`, `shutdown`, `restart`, `docker_start`, `docker_stop`,
`vm_start`, `vm_stop`, `vm_force_stop`, `vm_restart`. Host Bridge answers every one with
`HB1|T=ACK|ID=<n>|OK=1|MSG=<b64>` (done) or `OK=0` (refused or failed), `MSG` saying what happened in a few words
("Stopped web", "Host commands are turned off", "No container named web"). It answers within 15 s; the work itself
runs apart from the link, so a slow Docker or VM call never holds up frames. For `shutdown` and `restart` it also sends
the `HELLO` with `PWR=SHUTTING_DOWN` or `PWR=RESTARTING`, as in version 1.

**NET** (display to host, in place of `ESP=WIFI`): `STATE=CONNECTED|RSSI=<dBm>|IP=<ip>|SSID=<b64>`,
`STATE=DISCONNECTED|REASON=<n>|SSID=<b64 saved name>`, or `STATE=OFF` (no network saved). Sent when it changes and
every 60 s.

**Kept in version 2:** `ESP=BOOT,...` (it tells any Host Bridge the display restarted), `DEV`, `CFG`, `VIEW`, `UPD`,
`SET`, `WIFI`, `WAKE`, `GET`, `SHOT`.

## Layouts (only to a display whose `CAPS` lists `layout`; step 5b, 4 Dec 2026)

The display's pages are drawn from a **layout**: HOME's tiles (on up to four HOME pages), the info ring and up to eight
pages of the owner's own.
The Host Bridge web page's Pages editor makes one; Host Bridge sends it; the display checks it, saves it (NVS) and
draws from it. With no layout saved, or one it cannot read, the display draws its built-in default (today's pages) and
reports layout 0. Both halves run the same checks against `vectors/layout.json` (good and bad layouts, and the frames).

**The layout text.** UTF-8 lines ended by `\n` (a `\r` before it is ignored, blank lines are skipped), tokens separated
by single spaces, at most 8192 bytes. The first line is `HKL 1` (the format's version). Then, in any order:

- `HOME <grid> <tile> ...`: one per HOME page, 1 to 4 lines, in swipe order (the first is the HOME page the display
  starts on; added 5 Dec 2026, firmware 0.7.0, `CAPS` `homes`: a display without it refuses a second HOME line,
  `FORMAT`). `<grid>` is always `4`: the four places round the hub, `TL`, `TR`, `BL`, `BR` (a six-place
  grid was dropped on 5 Dec 2026, too small on this display; more tiles go on another HOME page; `6` is refused
  `FORMAT`). Each tile is `<place>:<icon>:<page>`, 1 to 4 tiles, each place at most once. An empty place is
  dark and does nothing.
- `RING <page> ...`: exactly one, 1 to 10 pages in swipe order, each at most once; only info pages (`INFO_*`) and
  metrics pages.
- `PAGE <id> <kind> <title b64> <items>`: at most eight, ids `P1` to `P8`, each at most once. `<kind>` is `METRICS`
  (`<items>`: 1 to 4 metric keys joined by `,`, each at most once) or `DOCKER` / `VMS` (a workload list: `<items>`: 1 to
  16 names, each base64, joined by `,`; 1 to 127 bytes each, at most 2048 bytes of names in the whole layout). The title
  is 1 to 32 bytes with no control characters.

Pages: `INFO_1` Network, `INFO_2` System, `INFO_3` CPU temperature, `INFO_4` disk temperature, `INFO_5` disk usage,
`INFO_8` Host, `INFO_7` Uptime, `DOCKER`, `VMS`, `SETTINGS_1`, `P1`-`P8`, and for a tile only `RING` (the first page
of the ring). A tile must open a page the layout has; some tile on some HOME page must open `SETTINGS_1` (the only way to the display's
settings, Shutdown and Restart). Icons: `play`, `docker`, `vms`, `info`, `settings`, `gauge`, `chart`, `thermometer`,
`disk`, `network`, `server`, `cpu`, `memory`, `clock`, `tv`, `database`, `shield`, `router`, `web`, `camera`, `robot`,
`download`, `puzzle`, `games` (`docker` and `vms` draw Home Assistant's icons on a Home Assistant host, as today).
Metric keys: `CPU`, `MEM`, `TEMP` (CPU °C), `DISKT` (disk °C), `DISKPCT`, `RX`, `TX`, `UP`.

The built-in default, the layout a display draws with none saved:

```
HKL 1
HOME 4 TL:vms:VMS TR:docker:DOCKER BL:info:RING BR:settings:SETTINGS_1
RING INFO_1 INFO_2 INFO_3 INFO_4 INFO_5 INFO_8 INFO_7
```

A workload list page shows only the containers (or VMs) named, in the host's order, with the same card; a name the
host does not have is left out. Its `VIEW` is its id with `PAGE_` in front (`PAGE_3`), as for a metrics page; Host
Bridge, which knows the layout, polls a workload list page as it polls `DOCKER` or `VMS`.

With several HOME pages, a swipe left or right on a HOME page goes to the next or previous one (round, as the ring),
and a row of dots at the bottom shows which; a swipe up (or a tap on a header) on any other page goes back to the HOME
page last shown. Their `VIEW`s are `HOME`, `HOME_2`, `HOME_3` and `HOME_4`.

**LAYOUT** (host to display):
- `OP=BEGIN|N=<1-2147483647>|SIZE=<bytes>|CRC=<8 lowercase hex>`: a layout follows; `N` is its number (Host Bridge
  counts up), `CRC` the CRC-32 (zlib's) of the text.
- `OP=DATA|OFF=<offset>|D=<b64>`: the text's bytes from `OFF`, in order, at most 2400 bytes a line before base64.
- `OP=END`: the display checks the size, the CRC and the layout, saves it and draws from it, then answers.

**LAYOUT** (display to host): `OP=OK|N=<n>` (saved and drawn), or `OP=ERR|N=<n>|CODE=<code>|MSG=<b64>`: nothing
changed on the display. Codes: `SIZE` (more or fewer bytes than `SIZE`, or over 8192), `CRC`, `ORDER` (a `DATA` out of
place, or `END` with no `BEGIN`), `VERSION` (not `HKL 1`), `FORMAT` (a line that does not read, or something given twice), `LIMIT` (too many or
too long), `REF` (an unknown page, icon or metric key, a tile opening a page the layout lacks, a ring page of the wrong
kind), `RULE` (no tile opens `SETTINGS_1`), `STORE` (it could not be saved). `MSG` says where in a few words ("line 2:
unknown icon \"plex\""). A new `BEGIN` drops an unfinished layout. No `DATA` for 15 s drops it too.

**DEV** gains `LAYOUT=<n>`: the number of the layout the display draws, `0` for the built-in default. `CAPS` gains
`layout`, and `homes` from firmware 0.7.0 (several HOME pages).
