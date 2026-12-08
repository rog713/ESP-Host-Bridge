"""The agent's firmware and settings work for the web page's Firmware tab.

The web UI writes one command a line on the agent's standard input (display_feed.CommandReader); the agent answers
with "fw" feed events (display_feed.FeedWriter.fw). The commands:

  update <path>        install the image at path (contracts/hb1/README.md, "The update exchange")
  core <dir>           read the display's crash record, save it in dir with the build it came from, erase it by SHA
  set KEY=VALUE ...    SET: BRIGHT, SSAVER, SLEEP, OFFLINE, BOOTSCR, PARTICLES (whole numbers)
  wifi <b64> <b64>     WIFI: the Wake Host network's name and password, base64 (an empty name, "-", forgets it)
  wake                 WAKE
  get dev|cfg          GET: the display sends DEV or CFG again

An update is a job with phases. "sending": the image goes over with firmware_usb.send_update on its own thread, and
the agent sends nothing else to the display (its receive buffer holds the window and no more). "confirming": after
DONE the display restarts into the new image, which confirms itself once it hears a HELLO naming its BOOT
(DEVBOOT): the agent's usual frames carry that. The job ends when a DEV from a new boot reports the new BUILD valid
(done), the old BUILD (rolled back: failed), or nothing does within CONFIRM_WAIT_S (failed).
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import queue
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from . import firmware_usb as fw

CONFIRM_WAIT_S = 150.0   # the new image has 90 s to confirm itself, after a restart of a few seconds
SETTING_KEYS = ("BRIGHT", "SSAVER", "SLEEP", "OFFLINE", "BOOTSCR", "PARTICLES")

Emit = Callable[..., None]


def caps_of(dev: Optional[Mapping[str, str]]) -> List[str]:
    return [c for c in str((dev or {}).get("CAPS", "")).split(",") if c]


class LineTap:
    """Takes the display's lines of some frame types (UPD, CORE) off the link for a job, as a firmware_usb.Link."""

    def __init__(self, prefixes: Tuple[str, ...], write: Callable[[str], None]) -> None:
        self.prefixes = prefixes
        self._write = write
        self.lines: "queue.Queue[str]" = queue.Queue()

    def wants(self, line: str) -> bool:
        return line.startswith(self.prefixes)

    def put(self, line: str) -> None:
        self.lines.put(line)

    def write_line(self, text: str) -> None:
        self._write(text if text.endswith("\n") else text + "\n")

    def read_line(self, timeout: float) -> Optional[str]:
        try:
            return self.lines.get(timeout=max(0.0, timeout))
        except queue.Empty:
            return None


class UpdateJob:
    """One firmware install, from BEGIN to the new image's DEV (see the module's description)."""

    def __init__(self, image: bytes, dev: Mapping[str, str], emit: Emit, clock: Callable[[], float] = time.monotonic
                 ) -> None:
        self.image = image
        self.new_build = fw.image_build_id(image)
        self.old_build = str(dev.get("BUILD", ""))
        self.old_boot = str(dev.get("BOOT", ""))
        self.info = fw.image_info(image)
        self.emit = emit
        self.clock = clock
        self.phase = "sending"
        self.confirm_deadline = 0.0
        self.tap: Optional[LineTap] = None
        self._last_progress = 0.0

    @property
    def sending(self) -> bool:
        return self.phase == "sending"

    @property
    def finished(self) -> bool:
        return self.phase in ("done", "failed")

    def start(self, write: Callable[[str], None], frame: Callable[..., str]) -> None:
        self.tap = LineTap(("HB1|T=UPD|",), write)
        self.emit("update", "sending", f"Sending {self.info.get('version') or 'the image'} to the display",
                  sent=0, size=len(self.image), build=self.new_build, old_build=self.old_build)
        threading.Thread(target=self._send, args=(frame,), name="hb-update", daemon=True).start()

    def _progress(self, sent: int, size: int) -> None:
        now = self.clock()
        if now - self._last_progress >= 0.5 or sent >= size:
            self._last_progress = now
            self.emit("update", "sending", f"Sent {sent * 100 // max(1, size)} %", sent=sent, size=size)

    def _send(self, frame: Callable[..., str]) -> None:
        assert self.tap is not None
        try:
            result = fw.send_update(self.tap, self.image, frame, progress=self._progress)
        except fw.UpdateError as e:
            self._finish(False, f"The display did not take the image: {e} ({e.code})")
            return
        except Exception as e:  # noqa: BLE001  a serial error: the link drops and the display keeps its image
            self._finish(False, f"The transfer stopped: {e}")
            return
        self.confirm_deadline = self.clock() + CONFIRM_WAIT_S
        self.phase = "confirming"
        self.tap = None
        self.emit("update", "confirming",
                  f"Sent in {result.seconds:.0f} s to {result.slot}; the display is restarting into it",
                  sent=len(self.image), size=len(self.image), slot=result.slot)

    def on_dev(self, dev: Mapping[str, str]) -> None:
        """A DEV from the display while confirming: judge it when it comes from a new boot."""
        if self.phase != "confirming" or str(dev.get("BOOT", "")) == self.old_boot:
            return
        build, img = str(dev.get("BUILD", "")), str(dev.get("IMG", ""))
        if build == self.new_build:
            if img == "valid":
                self._finish(True, f"Installed: {dev.get('FW', '')} runs from {dev.get('SLOT', '')}, confirmed")
            return   # pending: it confirms itself once it hears DEVBOOT
        if build == self.old_build:
            self._finish(False, "The new firmware did not confirm itself; the display went back to "
                                f"{dev.get('FW', '')} (rolled back)")
        else:
            self._finish(False, f"The display came back with another build ({build}), not {self.new_build}")

    def tick(self) -> None:
        if self.phase == "confirming" and self.clock() > self.confirm_deadline:
            self._finish(False, f"The display did not report the new firmware within {CONFIRM_WAIT_S:.0f} s")

    def _finish(self, ok: bool, message: str) -> None:
        self.phase = "done" if ok else "failed"
        self.tap = None
        (logging.info if ok else logging.warning)("firmware update: %s", message)
        self.emit("update", self.phase, message)


class CoreJob:
    """Reads the crash record, saves it with the build it came from, then erases it from the display by its SHA."""

    def __init__(self, out_dir: Path, dev: Mapping[str, str], emit: Emit) -> None:
        self.out_dir = out_dir
        self.dev = dict(dev)
        self.emit = emit
        self.tap: Optional[LineTap] = None
        self.finished = False

    def start(self, write: Callable[[str], None], frame: Callable[..., str]) -> None:
        self.tap = LineTap(("HB1|T=CORE|",), write)
        self.emit("core", "reading", "Reading the crash record")
        threading.Thread(target=self._run, args=(frame,), name="hb-core", daemon=True).start()

    def _run(self, frame: Callable[..., str]) -> None:
        assert self.tap is not None
        try:
            got = fw.read_crash_record(self.tap, frame)
            if got is None:
                self._finish("none", "The display has no crash record")
                return
            data, sha = got
            name = save_crash_record(self.out_dir, data, sha, self.dev)
            erased = fw.erase_crash_record(self.tap, frame, sha)
        except fw.UpdateError as e:
            self._finish("failed", f"The crash record could not be read: {e} ({e.code})")
            return
        except OSError as e:
            self._finish("failed", f"The crash record could not be saved: {e}")
            return
        except Exception as e:  # noqa: BLE001  a serial error
            self._finish("failed", f"Reading the crash record stopped: {e}")
            return
        self._finish("done", f"Saved {name}" + ("" if erased else "; the display kept a newer record"),
                     file=name, erased=erased)

    def _finish(self, phase: str, message: str, **extra: Any) -> None:
        self.tap = None
        self.finished = True
        self.emit("core", phase, message, **extra)


def core_build(data: bytes) -> str:
    """The BUILD of the image that crashed, from the core dump's ESP_CORE_DUMP_INFO note ("" when it has none).

    The note (ESP-IDF's ELF core dump format) holds a version word, then the crashed app's ELF SHA-256 as hex text,
    cut to the length the firmware keeps (16 characters here, the same as DEV's BUILD)."""
    name = b"ESP_CORE_DUMP_INFO\x00"
    at = data.find(name)
    if at < 0:
        return ""
    start = at + ((len(name) + 3) // 4) * 4 + 4
    end = data.find(b"\x00", start, start + 65)
    text = data[start:end if end >= 0 else start].decode("ascii", "replace").lower()
    return text[:16] if re.fullmatch(r"[0-9a-f]{16,64}", text) else ""


def save_crash_record(out_dir: Path, data: bytes, sha: str, dev: Mapping[str, str]) -> str:
    """Writes core-<FW>-<BUILD>-<sha>.bin and its .json (the build to decode it with) in out_dir; returns the name.

    FW and BUILD are those of the image that crashed, read from the record: after a crash the display may have gone
    back to its previous image, which is what DEV names. The version is DEV's when the builds agree, else that of a
    release kept beside out_dir (releases/<version>-<build>/), else "unknown"."""
    out_dir.mkdir(parents=True, exist_ok=True)
    safe = lambda s: "".join(c for c in str(s) if c.isalnum() or c in ".-_")[:32] or "unknown"  # noqa: E731
    running_build = str(dev.get("BUILD", ""))
    build = core_build(data) or running_build
    if build == running_build:
        fw = str(dev.get("FW", ""))
    else:
        known = sorted((out_dir.parent / "releases").glob(f"*-{build}")) if build else []
        fw = known[0].name[: -len(build) - 1] if known else "unknown"
    stem = f"core-{safe(fw)}-{safe(build)}-{sha[:12]}"
    (out_dir / f"{stem}.bin").write_bytes(data)
    meta = {"fw": fw, "build": build, "running_fw": dev.get("FW", ""), "running_build": running_build,
            "slot": dev.get("SLOT", ""), "sha256": sha, "size": len(data), "saved_at": int(time.time())}
    (out_dir / f"{stem}.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return f"{stem}.bin"


# ---- Settings, Wi-Fi, wake ------------------------------------------------------------------------------------------

def settings_frame(rest: str) -> Tuple[Optional[Dict[str, str]], str]:
    """The SET fields from "KEY=VALUE ..." (or None and why not)."""
    fields: Dict[str, str] = {}
    for part in rest.split():
        key, _, value = part.partition("=")
        key = key.strip().upper()
        if key not in SETTING_KEYS:
            return None, f"Unknown setting {key or part}"
        if not value.strip().isdigit():
            return None, f"{key} must be a whole number"
        fields[key] = str(int(value))
    if not fields:
        return None, "No settings given"
    return fields, ""


def _b64_ok(token: str, limit: int) -> bool:
    try:
        return len(base64.b64decode(token, validate=True)) <= limit
    except (ValueError, binascii.Error):
        return False


def wifi_frame(rest: str) -> Tuple[Optional[Dict[str, str]], str]:
    """The WIFI fields from "<b64 name> <b64 password>"; "-" stands for empty (forget the network)."""
    parts = rest.split()
    if len(parts) != 2:
        return None, "The Wi-Fi command needs a name and a password"
    ssid, password = ("" if p == "-" else p for p in parts)
    if not _b64_ok(ssid, 32) or not _b64_ok(password, 64):
        return None, "The Wi-Fi name or password is not valid"
    return {"SSID": ssid, "PASS": password}, ""


def load_image(path: str) -> Tuple[Optional[bytes], str]:
    """The image to install, checked to be this display's firmware (or None and why not)."""
    try:
        size = os.path.getsize(path)
        if size > 8 * 1024 * 1024:
            return None, "The image is too big"
        image = Path(path).read_bytes()
    except OSError as e:
        return None, f"The image could not be read: {e}"
    info = fw.image_info(image)
    if not info.get("ok"):
        return None, str(info.get("error") or "Not a Host Key firmware image")
    return image, ""
