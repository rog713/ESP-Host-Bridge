#!/usr/bin/env python3
"""Bench tool for the Host Key display: act as a minimal host over the USB link, and send updates.

  hb1_bench.py --port /dev/cu.usbmodemXXXX watch [--seconds 20]
      Prints every line from the display while sending HELLO and SYS once a second, as Host Bridge does.
  hb1_bench.py --port ... update build/host_key.bin
      Installs an image into the spare slot over the link (contracts/hb1/README.md, "The update exchange"),
      then watches the restart and reports the new image's DEV frame.
  hb1_bench.py --port ... reopen --times 20
      Opens and closes the port repeatedly and checks the display's BOOT id never changes (no resets).
  hb1_bench.py --port ... step3
      Checks step 3's behaviour on the display: settings round trip and persistence, the VIEW handshake, host offline
      timing, screensaver and sleep with the sleep line sequence, then puts the settings back.
  hb1_bench.py --port ... demo [--minutes 15]
      Plays a host with changing metrics, Docker containers and VMs, so every page has something to show, and answers
      the display's commands.

The fake host speaks HB1 version 2 (contracts/hb1/README.md "Version 2"): HELLO with PROTO=2 and its clock (TIME,
TZ), WORK with the base64 lists DOCK and VMS, and an ACK for every command the display sends (printed). With --proto 1
it is a version 1 host instead (no PROTO, DOCKTXT/VMSTXT, no answers), as the ESPHome-era Host Bridge was.
  hb1_bench.py --port ... waketest
      Gives the display a made-up wake target, lets the HOST OFFLINE screen come up, and listens on UDP port 9 for the
      wake packet while someone long-presses WAKE on the display.
  hb1_bench.py --port ... shot [--out shot.png] [--times 3]
      Asks for screenshots (contracts/hb1/README.md "Screenshots") while playing a host, reads them back with Host
      Bridge's own assembler (CRC checked), writes the last as PNG, and checks a second request during a picture is
      answered BUSY.
  hb1_bench.py --port ... update build/host_key.bin [--window 8]
      (as above) with up to --window DATA frames in flight (contracts/hb1/README.md, "The update exchange").
  hb1_bench.py --port ... core [--out core.bin] [--erase]
      Reads the display's crash record (contracts/hb1/README.md, "Crash records"), checked, into a file to decode with
      the archived ELF.
  hb1_bench.py --port ... recover elf-archive/<version>-<build>
      Writes an archived build with esptool over the cable, no button: for a display whose firmware does not start.
  hb1_bench.py --port ... layout [--file layout.txt] [--keep]
      Checks layouts (contracts/hb1/README.md "Layouts") on the display: a refused layout and a damaged transfer are
      answered with their codes and change nothing; a good one (two HOME pages and two layout pages, or --file) is answered
      OK once drawn and DEV reports its number; then the built-in default is sent back unless --keep.
  hb1_bench.py --port ... wifi [--secrets ../../esphome/secrets.yaml]
      Sends the Wake Host network, from an ESPHome secrets file (wifi_ssid, wifi_password) or typed in when asked
      (the password is not shown), without printing it.

The port is opened with DTR on and RTS off set before the open. The chip's USB-Serial-JTAG resets the chip when it
sees RTS on with DTR off; pyserial applies DTR before RTS, so any other order passes through that state.
"""

from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import os
import sys
import time
from pathlib import Path

import serial  # pyserial

SESSION = os.urandom(4).hex().upper()


def b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def clock_fields() -> dict[str, str]:
    """The host's clock for a version 2 HELLO: Unix seconds (UTC) and the local offset in minutes east of UTC."""
    offset = datetime.datetime.now().astimezone().utcoffset() or datetime.timedelta(0)
    return {"TIME": str(int(time.time())), "TZ": str(int(offset.total_seconds() // 60))}


# The bench host's answers to the display's commands (T=CMD -> T=ACK). Nothing is really started or stopped; shutdown
# and restart are refused so both looks of the display's answer toast can be seen.
def answer_for(verb: str, name: str) -> tuple[bool, str]:
    done = {"docker_start": "Started", "docker_stop": "Stopped", "vm_start": "Started", "vm_stop": "Stopping",
            "vm_force_stop": "Forced off", "vm_restart": "Restarting"}
    if verb in done:
        return (True, f"{done[verb]} {name}") if name else (False, "No name given")
    if verb == "display_sleep":
        return True, "Display asleep"
    if verb == "display_wake":
        return True, "Display awake"
    if verb in ("shutdown", "restart"):
        return False, "The bench host does not " + ("shut down" if verb == "shutdown" else "restart")
    return False, f"Unknown command {verb}"


def open_port(path: str) -> serial.Serial:
    port = serial.Serial()
    port.port = path
    port.baudrate = 115200
    port.timeout = 0.05
    port.dtr = True
    port.rts = False
    # Exclusive: pyserial does not lock by default, and a second program on the port (a Host Bridge agent left
    # running, say) would silently share the display's lines with the test.
    port.exclusive = True
    port.open()
    return port


class Link:
    proto = 2  # set from --proto in main()

    def __init__(self, port: serial.Serial, echo: bool = True) -> None:
        self.port = port
        self.echo = echo
        self.buf = b""
        self.seq = 0
        self.dev: dict[str, str] = {}
        self.last_sent = 0.0
        self.answered: list[tuple[str, str, bool, str]] = []  # (id, verb, ok, message) for each ACK sent

    def send(self, line: str) -> None:
        self.port.write(line.encode("utf-8") + b"\n")

    def send_frame(self, frame_type: str, **fields: str) -> None:
        self.seq += 1
        parts = [f"HB1|T={frame_type}|SEQ={self.seq}"] + [f"{k}={v}" for k, v in fields.items()]
        self.send("|".join(parts))

    def hello(self, **fields: str) -> None:
        """HELLO as this host's version sends it: version 2 adds PROTO, the clock and DEVBOOT (the display's BOOT from
        its last DEV, which a new image waits for before it confirms itself)."""
        if self.proto >= 2:
            fields = {**fields, "PROTO": "2", **clock_fields()}
            if self.dev.get("BOOT"):
                fields["DEVBOOT"] = self.dev["BOOT"]
        self.send_frame("HELLO", SESSION=SESSION, **fields)

    def answer(self, line: str) -> None:
        """Answers a version 2 command (HB1|T=CMD|ID=..|DO=..|NAME=..) with an ACK, and prints both."""
        f = fields_of(line)
        try:
            name = base64.b64decode(f.get("NAME", ""), validate=True).decode("utf-8")
        except ValueError:
            name = ""
        ok, msg = answer_for(f.get("DO", ""), name)
        self.send_frame("ACK", ID=f.get("ID", ""), OK="1" if ok else "0", MSG=b64(msg))
        self.answered.append((f.get("ID", ""), f.get("DO", ""), ok, msg))
        print(f"-- command {f.get('ID')}: {f.get('DO')}{' ' + repr(name) if name else ''} -> ACK OK={int(ok)} {msg!r}")

    def host_tick(self, cpu: float = 12.5, mem: float = 48.0) -> None:
        self.hello(HOSTNAME="bench", PWR="RUNNING")
        self.send_frame("SYS", MODE="GENERIC", CPU=f"{cpu:.1f}", MEM=f"{mem:.1f}", TEMPAV="0", UP="1", RX="0", TX="0")

    def lines(self):
        data = self.port.read(4096)
        if data:
            self.buf += data
        while b"\n" in self.buf:
            raw, self.buf = self.buf.split(b"\n", 1)
            line = raw.decode("utf-8", errors="replace").rstrip("\r")
            if line.startswith("HB1|T=DEV|"):
                self.dev = dict(p.split("=", 1) for p in line.split("|")[1:] if "=" in p)
            if line.startswith("HB1|T=CMD|") and self.proto >= 2:
                self.answer(line)
            yield line

    def wait_for(self, prefix: str, timeout: float, tick: bool = False) -> str | None:
        end = time.monotonic() + timeout
        next_tick = 0.0
        while time.monotonic() < end:
            if tick and time.monotonic() >= next_tick:
                self.host_tick()
                next_tick = time.monotonic() + 1.0
            for line in self.lines():
                if self.echo and not line.startswith("HB1|T=UPD|OP=ACK"):
                    print(line)
                if line.startswith(prefix):
                    return line
        return None


def cmd_watch(args: argparse.Namespace) -> int:
    link = Link(open_port(args.port))
    link.wait_for("\x00never", args.seconds, tick=True)
    print(f"-- DEV: {link.dev}" if link.dev else "-- no DEV frame seen")
    return 0 if link.dev else 1


def fields_of(line: str) -> dict[str, str]:
    return dict(p.split("=", 1) for p in line.split("|")[1:] if "=" in p)


def load_core_module(name: str):
    """A module of Host Bridge's package loaded alone (layout.py and firmware_usb.py need only the standard library)."""
    import importlib.util

    path = Path(__file__).resolve().parents[3] / "host-bridge" / "core" / "esp_host_bridge" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"hb_{name}", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[f"hb_{name}"] = module   # dataclasses look their module up while the class is made
    spec.loader.exec_module(module)
    return module


class LineLink:
    """firmware_usb's link (write_line, read_line) over this tool's Link, which answers the display's commands while
    it waits."""

    def __init__(self, link: "Link") -> None:
        self.link = link
        self.pending: list[str] = []

    def frame(self, kind: str, **fields: str) -> str:
        self.link.seq += 1
        return "|".join([f"HB1|T={kind}", f"SEQ={self.link.seq}"] + [f"{k}={v}" for k, v in fields.items()])

    def write_line(self, text: str) -> None:
        self.link.send(text)

    def read_line(self, timeout: float):
        deadline = time.monotonic() + timeout
        while not self.pending and time.monotonic() < deadline:
            self.pending.extend(self.link.lines())
        return self.pending.pop(0) if self.pending else None


def cmd_update(args: argparse.Namespace) -> int:
    image = open(args.image, "rb").read()
    sha = hashlib.sha256(image).hexdigest()
    link = Link(open_port(args.port), echo=False)
    link.send_frame("GET", WHAT="DEV")
    if link.wait_for("HB1|T=DEV|", 5, tick=True) is None:
        print("no DEV frame: is this the ESP-IDF firmware?")
        return 1
    before = dict(link.dev)
    print(f"before: build {before.get('BUILD')} in {before.get('SLOT')} ({before.get('IMG')})")
    print(f"sending {len(image)} bytes, sha256 {sha}")

    fw = load_core_module("firmware_usb")
    adapter = LineLink(link)
    shown = [-1]

    def progress(done: int, total: int) -> None:
        tenth = done * 10 // total
        if tenth != shown[0]:
            shown[0] = tenth
            print(f"  {done * 100 // total} %")

    try:
        result = fw.send_update(adapter, image, adapter.frame, progress=progress, window=args.window)
    except fw.UpdateError as e:
        print(f"update failed ({e.code}): {e}")
        return 1
    print(f"END: DONE into {result.slot} ({result.seconds:.1f} s, {len(image) / result.seconds / 1024:.0f} KB/s, "
          f"{result.resends} resends, {result.window} in flight)")

    # The display restarts; the port goes away and comes back. Reopen it and act as the host (HELLO with DEVBOOT)
    # until the new image confirms itself, or the old one comes back. Success is the new BUILD reported valid.
    link.port.close()
    if args.no_confirm:
        print("not answering the new image (--no-confirm): it should go back to the old one within 90 s")
        return 0
    want = fw.image_build_id(image)
    deadline = time.monotonic() + 150
    last = ""
    while time.monotonic() < deadline:
        time.sleep(1.0)
        try:
            link = Link(open_port(args.port), echo=args.verbose)
            while time.monotonic() < deadline:
                line = link.wait_for("HB1|T=DEV|", 2, tick=True)
                if line is None:
                    continue
                dev = link.dev
                text = f"build {dev.get('BUILD')} in {dev.get('SLOT')} ({dev.get('IMG')}), reset {dev.get('RESET')}"
                if text != last:
                    print(f"after:  {text}")
                    last = text
                if dev.get("BUILD") == want and dev.get("IMG") == "valid":
                    return 0
                if dev.get("BUILD") != want and want != before.get("BUILD"):
                    print("FAIL: the old image came back (the new one rolled back)")
                    return 1
        except (serial.SerialException, OSError):
            continue   # the port went away (a restart): open it again
    print("FAIL: the new image did not report itself confirmed in time")
    return 1


def cmd_reopen(args: argparse.Namespace) -> int:
    boot_ids = set()
    for i in range(args.times):
        link = Link(open_port(args.port), echo=False)
        link.send_frame("GET", WHAT="DEV")
        link.wait_for("HB1|T=DEV|", 3, tick=True)
        boot_ids.add(link.dev.get("BOOT"))
        print(f"open {i + 1}: BOOT {link.dev.get('BOOT')} RESET {link.dev.get('RESET')}")
        link.port.close()
        time.sleep(0.3)
    ok = len(boot_ids) == 1 and None not in boot_ids
    print("no resets" if ok else f"RESETS SEEN: {sorted(map(str, boot_ids))}")
    return 0 if ok else 1


class Clock:
    def __init__(self) -> None:
        self.t0 = time.monotonic()

    def __call__(self) -> float:
        return time.monotonic() - self.t0


def collect(link: Link, seconds: float, host: bool, log: list, clock: Clock) -> None:
    """Reads lines for a while, acting as the host (HELLO and SYS each second) when host is true."""
    end = time.monotonic() + seconds
    next_tick = 0.0
    while time.monotonic() < end:
        if host and time.monotonic() >= next_tick:
            link.host_tick()
            link.last_sent = clock()
            next_tick = time.monotonic() + 1.0
        for line in link.lines():
            log.append((clock(), line))


def is_command(line: str, verb: str) -> bool:
    """The display's command in either version: CMD=<verb> (version 1) or HB1|T=CMD|...|DO=<verb> (version 2)."""
    if line == f"CMD={verb}":
        return True
    return line.startswith("HB1|T=CMD|") and fields_of(line).get("DO") == verb


def first(log: list, needle: str, after: float = 0.0):
    for t, line in log:
        if t >= after and needle in line:
            return t, line
    return None


def cmd_step3(args: argparse.Namespace) -> int:
    clock = Clock()
    link = Link(open_port(args.port), echo=False)
    log: list = []
    results = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append(ok)
        print(f"{'ok  ' if ok else 'FAIL'} {name}{('  ' + detail) if detail else ''}")

    # Wake Display from the host, in case an earlier run left the display asleep.
    link.send_frame("WAKE")
    collect(link, 3, True, log, clock)
    link.send_frame("GET", WHAT="CFG")
    collect(link, 1, True, log, clock)
    cfg = first(log, "HB1|T=CFG|")
    check("GET CFG answers", cfg is not None, cfg[1] if cfg else "")
    original = fields_of(cfg[1]) if cfg else {}

    # Settings: out of range is clamped, the reply carries the effective values.
    mark = clock()
    link.send_frame("SET", OFFLINE="3", SLEEP="5", BOOTSCR="2")
    collect(link, 1, True, log, clock)
    cfg = first(log, "HB1|T=CFG|", mark)
    f = fields_of(cfg[1]) if cfg else {}
    check("SET answers CFG with clamped and effective values", f.get("OFFLINE") == "3" and f.get("BOOTSCR") == "5"
          and f.get("SLEEP") == "301", cfg[1] if cfg else "no CFG")
    # Back to a long sleep timeout so the display stays awake for the offline check (the offline screen is held back
    # in the screensaver and asleep, as the ESPHome firmware did).
    link.send_frame("SET", SLEEP="7200")
    collect(link, 1, True, log, clock)

    # VIEW: REQ=VIEW gets an answer at once.
    mark = clock()
    link.hello(HOSTNAME="bench", PWR="RUNNING", REQ="VIEW")
    collect(link, 1, True, log, clock)
    view = first(log, "HB1|T=VIEW|PAGE=", mark)
    check("REQ=VIEW answered", view is not None and view[0] - mark < 0.5, f"{view[0] - mark:.2f} s" if view else "")

    # Host offline: stop talking; the screen goes up 3 s after the last line, and down on the next line.
    collect(link, 2, True, log, clock)
    mark = link.last_sent  # the last line the display heard
    collect(link, 6, False, log, clock)
    shown = first(log, "host offline screen: shown", mark)
    check("offline screen 3 s after the host goes quiet", shown is not None and 2.9 <= shown[0] - mark <= 3.4,
          f"{shown[0] - mark:.1f} s" if shown else "never")
    mark = clock()
    collect(link, 1, True, log, clock)
    hidden = first(log, "host offline screen: hidden", mark)
    check("offline screen down on the next host line", hidden is not None and hidden[0] - mark < 0.5,
          f"{hidden[0] - mark:.2f} s" if hidden else "never")

    # Idle since boot or the last touch, so with these timeouts the display goes to the screensaver then sleeps.
    link.send_frame("SET", SSAVER="10", SLEEP="30")
    mark = clock()
    collect(link, 35, True, log, clock)
    saver = first(log, "-> screensaver", 0)
    asleep = first(log, "-> asleep", 0)
    check("screensaver reached", saver is not None)
    check("sleep reached", asleep is not None)
    sleeps = [t for t, line in log if is_command(line, "display_sleep")]
    gap = sleeps[1] - sleeps[0] if len(sleeps) >= 2 else -1
    check("display_sleep sent twice about 150 ms apart", len(sleeps) >= 2 and 0.08 <= gap <= 0.3, f"gap {gap:.3f} s")
    views_asleep = [t for t, line in log if line.startswith("HB1|T=VIEW") and asleep and t > asleep[0] + 0.5]
    mark = clock()
    link.hello(HOSTNAME="bench", PWR="RUNNING", REQ="VIEW")
    collect(link, 2, True, log, clock)
    view = first(log, "HB1|T=VIEW|PAGE=", mark)
    check("no VIEW while asleep", not views_asleep and view is None)
    mark = clock()
    link.send_frame("WAKE")
    collect(link, 2, True, log, clock)
    woke = first(log, "-> awake", mark)
    wake_line = next(((t, line) for t, line in log if t >= mark and is_command(line, "display_wake")), None)
    view = first(log, "HB1|T=VIEW|PAGE=", mark)
    check("WAKE wakes it, sends display_wake and VIEW", woke is not None and wake_line is not None and view is not None)

    # Settings survive a restart: GET DEV for the boot id, esptool-free restart is not available, so check NVS by
    # reading CFG back (persistence across a restart is checked by the update that follows).
    mark = clock()
    restore = {k: original[k] for k in ("BRIGHT", "SSAVER", "SLEEP", "OFFLINE", "BOOTSCR", "PARTICLES") if k in original}
    link.send_frame("SET", **restore)
    collect(link, 1, True, log, clock)
    cfg = first(log, "HB1|T=CFG|", mark)
    f = fields_of(cfg[1]) if cfg else {}
    check("settings put back", all(f.get(k) == v for k, v in restore.items()), cfg[1] if cfg else "no CFG")
    if args.verbose:
        for t, line in log:
            print(f"{t:7.2f} {line}")
    print(f"{sum(results)} of {len(results)} checks passed")
    return 0 if all(results) else 1


def read_secret(path: str, key: str) -> str:
    for raw in open(path, encoding="utf-8"):
        line = raw.split("#", 1)[0].rstrip()
        if line.startswith(key + ":"):
            value = line.split(":", 1)[1].strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            return value
    return ""


def cmd_shot(args: argparse.Namespace) -> int:
    # Host Bridge's own assembler, loaded alone (the package needs Flask, which this tool's Python may not have).
    import importlib.util

    path = Path(__file__).resolve().parents[3] / "host-bridge" / "core" / "esp_host_bridge" / "hb1_shot.py"
    spec = importlib.util.spec_from_file_location("hb1_shot", path)
    hb1_shot = importlib.util.module_from_spec(spec)
    sys.modules["hb1_shot"] = hb1_shot
    spec.loader.exec_module(hb1_shot)

    link = Link(open_port(args.port), echo=False)
    link.host_tick()
    if link.wait_for("HB1|T=DEV|", 5.0, tick=True) is None:
        link.send_frame("GET", WHAT="DEV")
        link.wait_for("HB1|T=DEV|", 3.0, tick=True)
    if "screenshot" not in link.dev.get("CAPS", ""):
        print(f"FAIL: the display does not list screenshot in CAPS ({link.dev.get('CAPS', '')})")
        return 1
    failures = 0
    shot = None
    for n in range(args.times):
        asm = hb1_shot.ShotAssembler()
        start = time.monotonic()
        link.send_frame("SHOT", OP="GET")
        if n == 0:
            link.send_frame("SHOT", OP="GET")   # a second request during the first: BUSY
        lines = bytes_in = 0
        busy = False
        shot = None
        next_tick = 0.0
        while time.monotonic() - start < 15 and shot is None:
            if time.monotonic() >= next_tick:
                link.host_tick()
                next_tick = time.monotonic() + 1.0
            for line in link.lines():
                if not line.startswith("HB1|T=SHOT|"):
                    if args.verbose:
                        print(line)
                    continue
                f = fields_of(line)
                if f.get("OP") == "ERR":
                    busy = busy or f.get("CODE") == "BUSY"
                    print(f"   {line}")
                    continue
                lines += 1
                bytes_in += len(line) + 1
                got = asm.feed(f)
                if got is not None:
                    shot = got
                elif f.get("OP") == "END":
                    print(f"FAIL: {asm.error}")
                    failures += 1
                    break
                if f.get("OP") == "END":
                    break
        took = time.monotonic() - start
        if shot is None:
            print(f"FAIL: screenshot {n + 1}: none within 15 s ({asm.error})")
            failures += 1
            continue
        print(f"screenshot {shot.shot_id}: {shot.page} [{','.join(shot.layers)}], CRC {shot.crc} ok, drawn in "
              f"{shot.draw_ms} ms, {lines} lines, {bytes_in} bytes, {took:.2f} s from request to last line")
        if n == 0 and not busy:
            print("FAIL: the second request during a picture was not answered BUSY")
            failures += 1
    if shot is not None:
        Path(args.out).write_bytes(hb1_shot.png_of(shot.pixels, shot.width, shot.height))
        print(f"wrote {args.out}")
    print("ok" if failures == 0 else f"FAIL: {failures}")
    return 0 if failures == 0 else 1


BENCH_LAYOUT = (
    "HKL 1\n"
    "HOME 4 TL:vms:VMS TR:docker:DOCKER BL:info:RING BR:settings:SETTINGS_1\n"
    "HOME 4 TL:play:P2 TR:gauge:P1\n"
    "RING INFO_1 P1 INFO_2 INFO_3 INFO_5 INFO_8 INFO_7\n"
    f"PAGE P1 METRICS {b64('OVERVIEW')} CPU,MEM,TEMP,DISKPCT\n"
    f"PAGE P2 DOCKER {b64('Web')} {b64('nginx')},{b64('redis')}\n"
)


def load_layout_module():
    return load_core_module("layout")


def cmd_layout(args: argparse.Namespace) -> int:
    L = load_layout_module()
    link = Link(open_port(args.port), echo=args.verbose)
    link.host_tick()
    link.send_frame("GET", WHAT="DEV")
    link.wait_for("HB1|T=DEV|", 5.0, tick=True)
    if "layout" not in link.dev.get("CAPS", "").split(","):
        print(f"FAIL: the display does not list layout in CAPS ({link.dev.get('CAPS', '')})")
        return 1
    start = int(link.dev.get("LAYOUT", "0") or 0)
    print(f"-- the display draws layout {start}")
    failures = 0

    def send(lines: list[str]) -> tuple[dict | None, float]:
        t0 = time.monotonic()
        for line in lines:
            link.seq += 1
            # The frames come without SEQ; it goes after T as in every host frame.
            magic, kind, rest = line.split("|", 2)
            link.send("|".join([magic, kind, f"SEQ={link.seq}", rest]))
        got = link.wait_for("HB1|T=LAYOUT|", 6.0, tick=True)
        return (L.parse_answer(fields_of(got)) if got else None), time.monotonic() - t0

    def dev_layout() -> int:
        link.dev = {}
        link.send_frame("GET", WHAT="DEV")
        link.wait_for("HB1|T=DEV|", 4.0, tick=True)
        return int(link.dev.get("LAYOUT", "-1") or -1)

    def check(ok: bool, what: str) -> None:
        nonlocal failures
        print(f"{'ok  ' if ok else 'FAIL'} {what}")
        if not ok:
            failures += 1

    bad = "HKL 1\nHOME 4 TL:info:RING\nRING INFO_1\n"
    answer, _ = send(L.frames(bad, start + 1))
    check(answer is not None and not answer["ok"] and answer["code"] == "RULE" and answer["number"] == start + 1,
          f"a layout with no Settings tile is refused RULE ({answer})")
    damaged = L.frames(L.DEFAULT_TEXT, start + 1)
    damaged[0] = damaged[0][:-8] + "00000000"
    answer, _ = send(damaged)
    check(answer is not None and answer["code"] == "CRC", f"a transfer with the wrong CRC is refused CRC ({answer})")
    check(dev_layout() == start, "after both refusals DEV still reports the layout it had")

    text = Path(args.file).read_text(encoding="utf-8") if args.file else BENCH_LAYOUT
    L.parse(text)
    number = start + 1
    answer, took = send(L.frames(text, number))
    check(answer is not None and answer["ok"] and answer["number"] == number,
          f"layout {number} ({len(text.encode())} bytes) answered OK once drawn, {took:.2f} s after the first line")
    check(dev_layout() == number, f"DEV reports LAYOUT={number}")
    if not args.keep:
        answer, _ = send(L.frames(L.DEFAULT_TEXT, number + 1))
        check(answer is not None and answer["ok"], "the built-in default sent back as a layout of its own")
    print("ok" if failures == 0 else f"FAIL: {failures}")
    return 0 if failures == 0 else 1


def cmd_core(args: argparse.Namespace) -> int:
    fw = load_core_module("firmware_usb")
    link = Link(open_port(args.port), echo=args.verbose)
    link.host_tick()
    link.send_frame("GET", WHAT="DEV")
    link.wait_for("HB1|T=DEV|", 5.0, tick=True)
    print(f"-- DEV: build {link.dev.get('BUILD')}, CORE={link.dev.get('CORE', '?')}, CAPS={link.dev.get('CAPS')}")
    adapter = LineLink(link)
    try:
        got = fw.read_crash_record(adapter, adapter.frame)
    except fw.UpdateError as e:
        print(f"FAIL ({e.code}): {e}")
        return 1
    if got is None:
        print("no crash record on the display")
        return 0
    record, sha = got
    Path(args.out).write_bytes(record)
    print(f"crash record: {len(record)} bytes, SHA-256 checked, written to {args.out}")
    print("decode it with the archived ELF of the build that crashed (elf-archive/<version>-<build>/host_key.elf):")
    print(f"  python -m esp_coredump info_corefile --core {args.out} --core-format raw <host_key.elf>")
    if args.erase:
        print("erased" if fw.erase_crash_record(adapter, adapter.frame, sha) else "FAIL: not erased (a newer one?)")
    return 0


def cmd_recover(args: argparse.Namespace) -> int:
    """Puts an archived build back over the cable with esptool, without any button: for a display whose firmware
    does not start. The chip's USB-Serial-JTAG resets into its ROM loader whatever the firmware is doing."""
    fw = load_core_module("firmware_usb")
    import subprocess
    import tempfile

    build = Path(args.build)
    esptool = [sys.executable, "-m", "esptool"]
    try:
        fw.check_archive(build, with_bootloader=args.with_bootloader)
    except ValueError as e:
        print(f"FAIL: {e}")
        return 1
    # The archive's partition table must be the one on the display, or otadata and the app land elsewhere.
    with tempfile.TemporaryDirectory() as tmp:
        table = Path(tmp) / "table.bin"
        done = subprocess.run(fw.read_table_command(esptool, args.port, table), capture_output=True, text=True)
        if done.returncode != 0 or not table.is_file():
            print(f"FAIL: could not read the display's partition table: {done.stdout[-400:]}{done.stderr[-400:]}")
            return 1
        if not fw.same_partition_table((build / "partition-table.bin").read_bytes(), table.read_bytes()):
            print("FAIL: this build's partition table differs from the display's; not writing it")
            return 1
    if args.erase_settings:
        print("erasing settings (NVS): the display starts on its defaults")
        if subprocess.run(fw.erase_settings_command(esptool, args.port)).returncode != 0:
            print("FAIL: esptool could not erase the settings")
            return 1
    cmd = fw.recovery_command(esptool, args.port, build, with_bootloader=args.with_bootloader)
    print("running: " + " ".join(cmd))
    done = subprocess.run(cmd)
    if done.returncode != 0:
        print(f"FAIL: esptool exited {done.returncode}")
        return 1
    want = fw.image_build_id((build / "host_key.bin").read_bytes())
    # The display starts the written build; wait for its DEV.
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        time.sleep(1.0)
        try:
            link = Link(open_port(args.port), echo=False)
        except (serial.SerialException, OSError):
            continue
        try:
            got = link.wait_for("HB1|T=DEV|", 8, tick=True)
        except (serial.SerialException, OSError):
            continue
        finally:
            link.port.close()
        if got is not None:
            d = link.dev
            print(f"display: {d.get('FW')} build {d.get('BUILD')} in {d.get('SLOT')} ({d.get('IMG')}), reset {d.get('RESET')}")
            if d.get("BUILD") == want and d.get("SLOT") == "ota_0":
                print("recovered")
                return 0
            print(f"FAIL: expected build {want} in ota_0")
            return 1
    print("FAIL: no DEV from the display after recovery")
    return 1


def cmd_wifi(args: argparse.Namespace) -> int:
    if args.secrets:
        ssid = read_secret(args.secrets, "wifi_ssid")
        password = read_secret(args.secrets, "wifi_password")
    else:
        import getpass

        ssid = input("Wi-Fi network name: ").strip()
        password = getpass.getpass("Wi-Fi password (not shown): ")
    if not ssid:
        print("no network name")
        return 1
    link = Link(open_port(args.port), echo=False)
    link.send_frame("WIFI", SSID=base64.b64encode(ssid.encode()).decode(), PASS=base64.b64encode(password.encode()).decode())
    reply = link.wait_for("HB1|T=CFG|", 5, tick=True)
    saved = fields_of(reply) if reply else {}
    print("network saved" if saved.get("WIFI") and saved.get("WIFIPW") == "1" else f"not confirmed: {reply}")
    line = link.wait_for("HB1|T=NET|STATE=CONNECTED" if link.proto >= 2 else "ESP=WIFI,STATE=CONNECTED", 30, tick=True)
    print("connected" if line else "not connected within 30 s")
    return 0 if line else 1


# (name, running, status text): includes names version 1 could not carry ('/', ';', '|', '=').
DEMO_DOCKER = [("nginx", True, "Up 3 days"), ("db/primary", True, "Up 3 days (healthy)"),
               ("redis", False, "Exited (0) 2 hours ago"), ("grafana", True, "Up 5 hours"),
               ("prometheus", True, "Up 5 hours"), ("backup-runner", False, "Exited (1) 1 day ago"),
               ("home-assistant", True, "Up 12 days"), ("a;b=c|d", True, "Up 12 days"),
               ("a-container-with-a-really-long-name-indeed", True, "Up 2 minutes"), ("unifi", False, "Created")]
# (name, state key, vCPUs or None, memory MiB or None, label)
DEMO_VMS = [("win11", "running", 4, 8192, "Running"), ("ubuntu/dev", "paused", 2, 4096, "Paused"),
            ("truenas", "shutoff", 2, 16384, "Shut off"), ("pfsense", "running", 2, 2048, "Running"),
            ("old-test-vm", "shutoff", None, 1024, "Shut off")]


def demo_work(proto: int) -> dict[str, str]:
    """WORK's list fields in this host's version, sorted as the display shows them."""
    docker = sorted(DEMO_DOCKER, key=lambda d: not d[1])
    rank = {"running": 0, "paused": 1}
    vms = sorted(DEMO_VMS, key=lambda v: rank.get(v[1], 2))
    if proto >= 2:
        return {"DOCK": ";".join(f"{b64(n)},{int(r)},{b64(s)}" for n, r, s in docker),
                "VMS": ";".join(f"{b64(n)},{k},{'' if c is None else c},{'' if m is None else m},{b64(label)}"
                                for n, k, c, m, label in vms)}
    # Version 1: '/' separators, so names holding '/' or ';' arrive cut (that is why version 2 exists).
    return {"DOCKTXT": ";".join(f"{n}/{s}" for n, _, s in docker),
            "VMSTXT": ";".join(f"{n}/{'stopped' if k == 'shutoff' else k}/{'' if c is None else c}/{'' if m is None else m}/{label}"
                               for n, k, c, m, label in vms)}


def cmd_demo(args: argparse.Namespace) -> int:
    import math

    link = Link(open_port(args.port), echo=False)
    link.send_frame("WAKE")
    end = time.monotonic() + args.minutes * 60
    t = 0
    print(f"playing a demo host for {args.minutes} minutes (Ctrl-C to stop); commands from the display are shown")
    try:
        while time.monotonic() < end:
            link.hello(HOSTNAME="bench-host", PWR="RUNNING", HOSTIP="192.168.1.20")
            wave = math.sin(t / 7.0)
            link.send_frame("SYS", MODE="GENERIC", CPU=f"{22 + 18 * wave + (t * 7) % 9:.1f}", MEM=f"{48 + 6 * math.sin(t / 23.0):.1f}",
                            TEMP=f"{51 + 9 * wave:.1f}", TEMPAV="1", UP=str(277000 + t), RX=str(int(3000 + 2500 * (1 + wave) + (t * 911) % 1500)),
                            TX=str(int(700 + 400 * (1 - wave))), IFACE="eth0", WOLMAC="02:00:00:00:B0:01",
                            DISK=f"{39 + 2 * math.sin(t / 40.0):.1f}", DISKTAV="1", DISKPCT="63.4")
            if t % 3 == 0:
                link.send_frame("WORK", DOCKEN="1", VMSEN="1", **demo_work(link.proto))
            stop = time.monotonic() + 1.0
            while time.monotonic() < stop:
                for line in link.lines():
                    if line.startswith(("CMD=", "HB1|T=VIEW", "HB1|T=NET", "ESP=WIFI")):
                        print(line)
            t += 1
    except KeyboardInterrupt:
        pass
    return 0


TEST_MAC = "02:00:00:00:B0:01"  # locally administered: no real device has it


def cmd_waketest(args: argparse.Namespace) -> int:
    import socket

    listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("", 9))
    listener.settimeout(0.2)
    link = Link(open_port(args.port), echo=False)
    link.send_frame("WAKE")
    link.send_frame("SET", OFFLINE="3")
    link.send_frame("SYS", MODE="GENERIC", IFACE="bench0", WOLMAC=TEST_MAC)
    link.wait_for("HB1|T=CFG|", 3, tick=True)
    link.send_frame("SYS", MODE="GENERIC", IFACE="bench0", WOLMAC=TEST_MAC)
    print("HOST OFFLINE should be on the display within 3 s. Long-press WAKE (you have 90 s).")
    want = bytes([0xFF] * 6) + bytes.fromhex(TEST_MAC.replace(":", "")) * 16
    end = time.monotonic() + 90
    got = None
    while time.monotonic() < end and got is None:
        for line in link.lines():
            if "Wake Host" in line or "Wi-Fi" in line:
                print(line)
        try:
            data, sender = listener.recvfrom(2048)
        except socket.timeout:
            continue
        if data == want:
            got = sender
    link.send_frame("SET", OFFLINE="15")
    link.host_tick()
    print(f"wake packet for {TEST_MAC} received from {got[0]}" if got else "no wake packet received")
    return 0 if got else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", required=True)
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--proto", type=int, choices=(1, 2), default=2,
                        help="the HB1 version the fake host speaks (default 2)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    watch = sub.add_parser("watch")
    watch.add_argument("--seconds", type=float, default=20)
    update = sub.add_parser("update")
    update.add_argument("image")
    update.add_argument("--window", type=int, default=8, help="DATA frames in flight (1 = one at a time)")
    update.add_argument("--no-confirm", action="store_true",
                        help="stop after DONE without answering the new image (it must roll back)")
    core = sub.add_parser("core")
    core.add_argument("--out", default="core.bin")
    core.add_argument("--erase", action="store_true", help="erase the record once it is read")
    recover = sub.add_parser("recover")
    recover.add_argument("build", help="an archived build folder (elf-archive/<version>-<build>)")
    recover.add_argument("--with-bootloader", action="store_true", help="also write the archive's bootloader")
    recover.add_argument("--erase-settings", action="store_true",
                         help="erase settings and the layout (NVS) first, for a crash that comes from them")
    reopen = sub.add_parser("reopen")
    reopen.add_argument("--times", type=int, default=20)
    sub.add_parser("step3")
    sub.add_parser("waketest")
    demo = sub.add_parser("demo")
    demo.add_argument("--minutes", type=float, default=15)
    shot = sub.add_parser("shot")
    shot.add_argument("--out", default="shot.png")
    shot.add_argument("--times", type=int, default=3)
    layout = sub.add_parser("layout")
    layout.add_argument("--file", help="a layout text to send instead of the six-tile bench layout")
    layout.add_argument("--keep", action="store_true", help="leave the layout on the display")
    wifi = sub.add_parser("wifi")
    wifi.add_argument("--secrets", help="ESPHome secrets file; without it the tool asks")
    args = parser.parse_args()
    Link.proto = args.proto
    commands = {"watch": cmd_watch, "update": cmd_update, "reopen": cmd_reopen, "step3": cmd_step3, "wifi": cmd_wifi,
                "waketest": cmd_waketest, "demo": cmd_demo, "shot": cmd_shot, "layout": cmd_layout, "core": cmd_core,
                "recover": cmd_recover}
    return commands[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
